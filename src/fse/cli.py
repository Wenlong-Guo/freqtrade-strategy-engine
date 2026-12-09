"""The FSE command line."""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import sys
import time
from pathlib import Path

from .execution import (
    analysis_report,
    enqueue_native,
    execution_store,
    run_backtest,
    verify_archive,
)
from .project import Project, available_backends
from .release import release_report
from .spec import MAX_SPEC_BYTES, Spec, ValidationError, encode_json
from .store import open_store
from .worker import WorkerSettings, work_once


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fse", description="Run and resume Freqtrade research tasks.",
                                     allow_abbrev=False)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="strategy project directory")
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="initialize project and selected store")
    init.add_argument("--name", help="project name")
    init.add_argument("--backend", choices=available_backends(), help="storage backend (default: sqlite)")
    init.add_argument("--database-env", help="environment variable holding the remote database connection")
    init.add_argument("--postgres-schema", help="PostgreSQL schema for this store")
    init.add_argument("--remember-connection", action="store_true", help="save the connection privately in .fse")
    commands.add_parser("doctor", help="check the current project and storage connection")
    prepare = commands.add_parser("prepare", help="freeze and register a task iteration")
    prepare.add_argument("--file", required=True, help="task JSON file or - for stdin")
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
    worker.add_argument("--poll-interval", type=int, help="poll every 1–60 seconds instead of running once")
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
    return parser


def _spec_bytes(file: str) -> bytes:
    if file == "-":
        return sys.stdin.buffer.read(MAX_SPEC_BYTES + 1)
    with Path(file).open("rb") as stream:
        return stream.read(MAX_SPEC_BYTES + 1)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        root = args.project.resolve(strict=True)
        if not root.is_dir():
            raise ValidationError("Project directory is required.")
        if args.command == "init":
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
                result = {
                    **store.health(),
                    "mcp_installed": importlib.util.find_spec("mcp") is not None,
                    "freqtrade_on_path": shutil.which("freqtrade") is not None,
                    "worker_configured": project.worker_settings_path().is_file(),
                }
            elif args.command == "prepare":
                result = store.prepare(Spec.freeze(_spec_bytes(args.file), root))
            elif args.command == "submit":
                result = enqueue_native(execution_store(store), args.job, args.profile)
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
                previous: dict[str, object] = {}
                while True:
                    result = work_once(durable, settings, native=not args.analysis_only, analysis=not args.native_only)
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
                from .server import serve

                store.health()
                serve(store)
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
