"""The FSE command line."""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
import time
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from .execution import (
    analysis_report,
    enqueue_native,
    execution_store,
    run_backtest,
    verify_archive,
)
from .grants import grant_hyperopt
from .loop import loop_status, preflight, reconcile_fault, set_pause, start_loop
from .project import Project, available_backends
from .release import release_report
from .spec import MAX_SPEC_BYTES, Spec, ValidationError, encode_json, exact_object, parse_json
from .store import open_store
from .worker import WorkerSettings, work_once


def _version() -> str:
    try:
        return version("freqtrade-strategy-engine")
    except PackageNotFoundError:
        return "source checkout"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fse", description="Run and resume Freqtrade research tasks.",
                                     allow_abbrev=False)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="strategy project directory")
    parser.add_argument("--version", action="version", version=f"fse {_version()}")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="initialize project and selected store")
    init.add_argument("--name", help="project name")
    init.add_argument("--backend", choices=available_backends(), help="storage backend (default: sqlite)")
    init.add_argument("--database-env", help="environment variable holding the remote database connection")
    init.add_argument("--postgres-schema", help="PostgreSQL schema for this store")
    init.add_argument("--remember-connection", action="store_true", help="save the connection privately in .fse")
    doctor = commands.add_parser("doctor", help="check the current project and storage connection")
    doctor.add_argument("--verify-skills", action="store_true", help="require the distributed and project skill sets")
    prepare = commands.add_parser("prepare", help="freeze and register a task iteration")
    prepare.add_argument("--file", required=True, help="task JSON file or - for stdin")
    discovery = commands.add_parser("discovery", help="read optional research discovery and queue status")
    discovery.add_argument("--task", required=True, help="project task identifier")
    status = commands.add_parser("status", help="list tasks or inspect a task, job, or event page")
    target = status.add_mutually_exclusive_group()
    target.add_argument("--task", help="task identifier")
    target.add_argument("--job", help="job UUID")
    target.add_argument("--events", action="store_true", help="read project events")
    status.add_argument("--include-spec", action="store_true", help="include the full frozen job specification")
    status.add_argument("--result", action="store_true", help="read the archived result for --job")
    status.add_argument("--after", type=int, default=0, help="event cursor")
    status.add_argument("--limit", type=int, default=50, help="page size")
    status.add_argument("--offset", type=int, default=0, help="task list offset")
    run = commands.add_parser("run", help="run a frozen native job locally or recover its terminal result")
    run.add_argument("--job", required=True, help="job UUID returned by prepare")
    run.add_argument("--executable", help="Freqtrade executable to use when starting a prepared job")
    submit = commands.add_parser("submit", help="archive inputs and queue a frozen job for a worker")
    submit.add_argument("--job", required=True, help="job UUID returned by prepare")
    submit.add_argument("--profile", required=True, help="worker profile assigned to this job")
    worker = commands.add_parser("worker", help="process a configured native or analysis queue")
    stages = worker.add_mutually_exclusive_group()
    stages.add_argument("--native-only", action="store_true", help="execute native jobs and recover receipts")
    stages.add_argument("--analysis-only", action="store_true", help="process completed results with the configured command")
    stages.add_argument("--continuation-only", action="store_true", help="resume active loops and process their decisions")
    worker.add_argument("--poll-interval", type=int, help="poll every 1–60 seconds instead of running once")
    loop = commands.add_parser("loop", help="authorize, inspect and resume project research loops")
    loop_commands = loop.add_subparsers(dest="action", required=True)
    check = loop_commands.add_parser("preflight", help="verify original job and evidence bindings without writing")
    source = check.add_mutually_exclusive_group(required=True)
    source.add_argument("--file", help="loop input JSON or - for stdin")
    source.add_argument("--external", help="external history reference JSON or - for stdin")
    start = loop_commands.add_parser("start", help="authorize a frozen loop for the configured worker")
    start.add_argument("--file", required=True, help="loop input JSON or - for stdin")
    grant = loop_commands.add_parser("grant-hyperopt", help="add audited, expiring Hyperopt epochs to an existing loop")
    grant.add_argument("--task", required=True, help="registered loop task identifier")
    grant.add_argument("--file", required=True, help="grant authorization JSON file or - for stdin")
    grant.add_argument("--resume", action="store_true",
                       help="explicitly resume a budget-exhausted loop when its saved request still fits")
    for name in ("status", "history", "pause", "resume", "reconcile"):
        loop_action = loop_commands.add_parser(name)
        loop_action.add_argument("--task", required=True, help="loop task identifier")
        if name in ("resume", "reconcile"):
            loop_action.add_argument("--expected-revision", type=int, required=name == "reconcile")
            loop_action.add_argument("--expected-request-sha256", required=name == "reconcile")
        if name == "reconcile":
            loop_action.add_argument("--record-pause", help="record a verified pause after grant expiry (JSON file or -)")
            loop_action.add_argument("--expected-response-sha256", help="SHA-256 of the verified pause bytes")
        if name == "resume":
            loop_action.add_argument("--expected-recorded-response-sha256",
                                     help="bind a separately authorized resume to the recorded pause")
        if name == "pause":
            loop_action.add_argument("--reason", help="operator reason to record")
    search = commands.add_parser("search", help="plan and reconcile a frozen indicator search")
    search_actions = search.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("plan", "count legal points and plan coverage"), ("freeze", "freeze training input hashes and search budgets"),
        ("grid", "list the ordinary backtests for a frozen run"), ("reconcile", "measure actual work from native receipts"),
    ):
        subcommand = search_actions.add_parser(action, help=help_text)
        subcommand.add_argument("--file", required=True, help="search JSON file or - for stdin")
        if action == "grid":
            subcommand.add_argument("--run", required=True, help="frozen structure/fold/seed key")
    archive = commands.add_parser("archive", help="list, verify, or restore original job evidence")
    archive_commands = archive.add_subparsers(dest="action", required=True)
    for action in ("list", "verify", "restore"):
        item = archive_commands.add_parser(action)
        item.add_argument("--job", required=True, help="job UUID")
        if action == "restore":
            item.add_argument("--output", required=True, type=Path, help="new directory for restored evidence")
    analyze = commands.add_parser("analyze", help="record or read hash-bound analysis")
    analyze.add_argument("--job", required=True, help="job UUID")
    report = analyze.add_mutually_exclusive_group(required=True)
    report.add_argument("--file", help="analysis JSON file or - for stdin")
    report.add_argument("--id", help="analysis identifier to read")
    release = commands.add_parser("release", help="record a release evidence assessment for a frozen candidate")
    release.add_argument("--job", required=True, help="candidate holdout backtest job UUID")
    release.add_argument("--file", required=True, help="JSON references to archived evidence, or - for stdin")
    commands.add_parser("mcp", help="serve read-only project tools over MCP stdio")
    web = commands.add_parser("web", help="export or serve a read-only research viewer")
    web_actions = web.add_subparsers(dest="web_action", required=True)
    export = web_actions.add_parser("export", help="publish an allowlisted JSON snapshot")
    export.add_argument("--directory", required=True, type=Path, help="snapshot output directory")
    serve = web_actions.add_parser("serve", help="serve the snapshot over authenticated TLS")
    serve.add_argument("--directory", required=True, type=Path, help="snapshot directory")
    serve.add_argument("--host", default="127.0.0.1", help="literal IP address to bind (default: loopback)")
    serve.add_argument("--port", type=int, default=8787, help="HTTPS port (default: 8787)")
    serve.add_argument("--username", default="viewer", help="Basic authentication username")
    serve.add_argument("--password-file", required=True, type=Path, help="private file containing one password line")
    serve.add_argument("--certfile", required=True, type=Path, help="TLS certificate PEM file")
    serve.add_argument("--keyfile", required=True, type=Path, help="TLS private key PEM file")
    serve.add_argument("--allow-network", action="append", default=[], metavar="CIDR",
                       help="allowed client IP or CIDR; repeat to add networks")
    web_status = web_actions.add_parser("status", help="read the exported snapshot timestamp and counts")
    web_status.add_argument("--directory", required=True, type=Path, help="snapshot directory")
    return parser


def _spec_bytes(file: str, limit: int = MAX_SPEC_BYTES) -> bytes:
    if file == "-":
        return sys.stdin.buffer.read(limit + 1)
    with Path(file).open("rb") as stream:
        return stream.read(limit + 1)


def _search(root: Path, args: argparse.Namespace) -> dict:
    from .search import SearchError, freeze_search_budget, grid_points, plan_search, reconcile_search
    from .search_jobs import MAX_SEARCH_BYTES, file_hashes, reconcile_jobs

    raw = _spec_bytes(args.file, MAX_SEARCH_BYTES)
    if len(raw) > MAX_SEARCH_BYTES:
        raise ValidationError("Search JSON exceeds 8 MiB.")
    data = parse_json(raw)
    try:
        if args.action == "plan":
            return plan_search(data)
        if args.action == "freeze":
            if isinstance(data, dict) and "input_hashes" in data:
                envelope = exact_object(data, "spec", "input_hashes")
                hashes = envelope["input_hashes"]
            else:
                envelope = exact_object(data, "spec", "inputs")
                hashes = file_hashes(root, envelope["inputs"])
            return freeze_search_budget(envelope["spec"], hashes)
        if args.action == "grid":
            return {"run_key": args.run, "points": list(grid_points(data, args.run))}
        if isinstance(data, dict) and "jobs" in data:
            envelope = exact_object(data, "frozen", "jobs")
            store = execution_store(open_store(Project.load(root)))
            return reconcile_jobs(store, envelope["frozen"], envelope["jobs"])
        envelope = exact_object(data, "frozen", "receipts")
        return reconcile_search(envelope["frozen"], envelope["receipts"])
    except SearchError as exc:
        raise ValidationError(str(exc)) from None


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        root = args.project.resolve(strict=True)
        if not root.is_dir():
            raise ValidationError("Project directory is required.")
        if args.command == "web":
            if args.web_action == "serve":
                from .web import serve

                serve(args.directory, host=args.host, port=args.port, username=args.username,
                      password_file=args.password_file, certfile=args.certfile, keyfile=args.keyfile,
                      allow_network=args.allow_network)
                return 0
            if args.web_action == "export":
                from .web_export import export_snapshot

                result = export_snapshot(open_store(Project.load(root)), args.directory)
            else:
                from .web import resolve_snapshot_root
                from .web_export import MAX_WEB_FILE_BYTES

                snapshot, snapshot_id = resolve_snapshot_root(args.directory)
                target = snapshot / "overview.json"
                if target.is_symlink():
                    raise ValidationError("Web overview must not be a symbolic link.")
                target = target.resolve(strict=True)
                if target.parent != snapshot or target.stat().st_size > MAX_WEB_FILE_BYTES:
                    raise ValidationError("Web overview is missing or exceeds the 256 MiB limit.")
                overview = parse_json(target.read_bytes())
                if not isinstance(overview, dict):
                    raise ValidationError("Web overview has an invalid schema.")
                result = {key: overview[key] for key in ("schema_version", "generated_at") if key in overview}
                result["tasks"] = len(overview.get("tasks", [])) if isinstance(overview.get("tasks", []), list) else 0
                result["jobs"] = len(overview.get("jobs", [])) if isinstance(overview.get("jobs", []), list) else 0
                if snapshot_id is not None:
                    result["snapshot_id"] = snapshot_id
        elif args.command == "discovery":
            from .discovery import status as discovery_status

            result = discovery_status(root, args.task)
        elif args.command == "search":
            result = _search(root, args)
        elif args.command == "loop" and args.action == "preflight":
            raw = _spec_bytes(args.external if args.external is not None else args.file)
            if args.external is not None:
                result = preflight(root, raw, external_only=True)
            else:
                data = parse_json(raw) if len(raw) <= MAX_SPEC_BYTES else None
                durable = None
                if isinstance(data, dict) and "external" not in data:
                    durable = execution_store(open_store(Project.load(root)))
                result = preflight(root, raw, durable)
        elif args.command == "init":
            project = Project.create(root, args.name, args.backend, args.database_env, args.postgres_schema)
            if args.remember_connection:
                project.remember_database_url()
            store = open_store(project)
            store.initialize()
            result = {**store.health(), "config": project.config}
        else:
            project = Project.load(root)
            store = open_store(project)
            if args.command == "doctor":
                from .integrity import skill_report
                skills = skill_report(project.root)
                result = {
                    "skills": skills,
                    **store.health(),
                    "fse_version": _version(),
                    "mcp_installed": importlib.util.find_spec("mcp") is not None,
                    "freqtrade_on_path": shutil.which("freqtrade") is not None,
                    "worker_configured": project.worker_settings_path().is_file(),
                }
                if args.verify_skills and not (skills["distribution"]["valid"] and skills["project"]["valid"]):
                    result["ready"] = False
                    print(encode_json(result))
                    return 1
            elif args.command == "prepare":
                result = store.prepare(Spec.freeze(_spec_bytes(args.file), root))
            elif args.command == "submit":
                result = enqueue_native(execution_store(store), args.job, args.profile)
            elif args.command == "loop":
                durable = execution_store(store)
                if args.action == "start":
                    result = start_loop(durable, WorkerSettings.load(durable), _spec_bytes(args.file))
                elif args.action == "grant-hyperopt":
                    result = grant_hyperopt(durable, args.task, _spec_bytes(args.file), resume=args.resume)
                elif args.action == "history":
                    result = {"task": args.task, "decisions": durable.loop_history(args.task)}
                elif args.action == "status":
                    result = loop_status(durable, args.task)
                elif args.action == "reconcile":
                    pause = _spec_bytes(args.record_pause) if args.record_pause is not None else None
                    result = reconcile_fault(durable, args.task, WorkerSettings.load(durable),
                                             expected_revision=args.expected_revision,
                                             expected_request_sha256=args.expected_request_sha256,
                                             record_pause=pause,
                                             expected_response_sha256=args.expected_response_sha256)
                else:
                    settings = WorkerSettings.load(durable) if args.action == "resume" else None
                    response_pin = getattr(args, "expected_recorded_response_sha256", None)
                    result = set_pause(durable, args.task, settings, getattr(args, "reason", None),
                                       expected_revision=getattr(args, "expected_revision", None),
                                       expected_request_sha256=getattr(args, "expected_request_sha256", None),
                                       expected_recorded_response_sha256=response_pin)
            elif args.command == "release":
                durable = execution_store(store)
                report = release_report(durable, args.job, _spec_bytes(args.file))
                result = {**durable.record_analysis(args.job, report), **report["findings"]}
            elif args.command == "worker":
                durable = execution_store(store)
                settings = WorkerSettings.load(durable)
                interval = args.poll_interval
                if interval is not None and not 1 <= interval <= 60:
                    raise ValidationError("Worker poll interval must be 1–60 seconds.")
                if args.analysis_only and settings.analysis is None:
                    raise ValidationError("Configure an analysis command before starting an analysis-only worker.")
                if args.continuation_only and settings.continuation is None:
                    raise ValidationError("Configure the continuation command before starting a continuation worker.")
                previous: dict[str, object] = {}
                while True:
                    result = work_once(durable, settings, native=not (args.analysis_only or args.continuation_only),
                                       analysis=not (args.native_only or args.continuation_only),
                                       continuation=not (args.native_only or args.analysis_only))
                    if interval is None:
                        break
                    if result != previous:
                        print(encode_json(result), flush=True)
                        previous = result
                    time.sleep(interval)
            elif args.command in {"run", "archive", "analyze"} or (args.command == "status" and args.result):
                durable = execution_store(store)
                if args.command == "run":
                    result = run_backtest(durable, args.job, args.executable)
                elif args.command == "archive":
                    if args.action == "list":
                        result = {"job_id": args.job, "artifacts": durable.archive(args.job)}
                    else:
                        result = verify_archive(durable, args.job, getattr(args, "output", None))
                elif args.command == "analyze":
                    result = (durable.analysis(args.job, args.id) if args.id is not None
                              else durable.record_analysis(args.job, analysis_report(_spec_bytes(args.file))))
                else:
                    if args.job is None or args.include_spec:
                        raise ValidationError("Use --job without --include-spec when requesting a result.")
                    result = durable.result(args.job)
            elif args.command == "mcp":
                from .server import serve as serve_mcp

                store.health()
                serve_mcp(store)
                return 0
            elif args.task is not None:
                result = store.task(args.task)
            elif args.job is not None:
                result = store.job(args.job, include_spec=args.include_spec)
            elif args.events:
                result = store.events(after=args.after, limit=args.limit)
            else:
                result = {"tasks": store.tasks(limit=args.limit, offset=args.offset)}
        print(encode_json(result))
    except ValidationError as exc:
        print(f"fse: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError, UnicodeError):
        print("fse: Cannot access the project, task input or state directory.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
