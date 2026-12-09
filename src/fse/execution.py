"""Persist a local native run and reconcile its terminal receipt."""

from __future__ import annotations

import contextlib
import operator
import os
import shutil
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

from .archive import manifest
from .dispatch import (
    dispatch_status,
    dispatched_process,
    expired_dispatch,
    mark_dispatch,
    staged_work,
    wait_for_process,
    workspace_hash,
)
from .native import (
    LAUNCH_MARKER,
    NativeOutcome,
    _atomic_write,
    _worker_environment,
    collect_backtest,
    freeze_backtest,
    interrupted_artifacts,
    prepare_workspace,
    start_worker,
)
from .project import BACKENDS
from .spec import (
    DIGEST,
    MAX_SPEC_BYTES,
    ValidationError,
    digest,
    encode_json,
    exact_object,
    parse_json,
)
from .store import ResearchStore, Store, StoreError

NATIVE_SOURCE = "freqtrade_closed_trades"
GATE_OPERATORS = {"<": operator.lt, "<=": operator.le, "==": operator.eq, ">=": operator.ge, ">": operator.gt}


def execution_store(store: ResearchStore) -> Store:
    if not isinstance(store, Store) or store.project.backend not in BACKENDS:
        raise StoreError("This storage adapter does not provide native execution and archival.")
    return store


def _gates(gates: list[dict[str, Any]], statistics: dict[str, Any]) -> list[dict[str, Any]]:
    units = {"total_trades": "count", "profit_total": "ratio", "max_drawdown_account": "ratio",
             "profit_total_abs": statistics.get("stake_currency")}
    checks = []
    for gate in gates:
        metric = gate["metric"]
        value = statistics.get(metric)
        if (gate["source"] != NATIVE_SOURCE or units.get(metric) != gate["unit"]
                or type(value) not in (int, float, Decimal)):
            checks.append({**gate, "status": "insufficient_evidence"})
            continue
        numeric = Decimal(str(value))
        if not numeric.is_finite():
            checks.append({**gate, "status": "insufficient_evidence"})
            continue
        passed = GATE_OPERATORS[gate["op"]](numeric, gate["threshold"])
        checks.append({**gate, "value": numeric, "status": "pass" if passed else "fail"})
    return checks


def _recover(store: Store, job: dict[str, Any], work: Path) -> dict[str, Any]:
    job_id, sha = job["job_id"], job["input_sha256"]
    try:
        outcome = collect_backtest(work, job_id, sha)
    except (OSError, ValidationError):
        # Another process may have archived this exact receipt and reclaimed scratch space.
        saved = store.result(job_id)
        if saved["state"] in {"completed", "failed"}:
            return saved
        raise
    if outcome is None:
        saved = store.result(job_id)
        if saved["state"] == "claimed":
            return {**saved, "receipt_pending": True}
        return saved

    return _archive_native(store, job, work, outcome)


def _archive_native(store: Store, job: dict[str, Any], work: Path, outcome: NativeOutcome, *,
                    expired_lease: str | None = None, retain_work: bool = False) -> dict[str, Any]:
    job_id, sha = job["job_id"], job["input_sha256"]
    native = {**outcome.metadata, "kind": job["spec"]["execution"]["kind"]}
    checks = _gates(job["spec"]["gates"], native.get("statistics", {}) if outcome.success else {})
    store.finish_backtest(job_id, sha, outcome.success, {**native, "gate_checks": checks}, outcome.files,
                          expired_lease=expired_lease)
    saved = store.result(job_id)
    # Only reclaim this project's terminal job directory after reading back the archived bytes.
    for _ in store.evidence(job_id):
        pass
    if retain_work:
        return {**saved, "work_retained": True}
    if work.exists() and work == store.project.work_path(job_id):
        try:
            shutil.rmtree(work)
        except FileNotFoundError:
            pass
        except OSError:
            return {**saved, "work_retained": True}
    return saved


def _frozen_files(root: Path, spec: dict[str, Any]) -> dict[str, bytes]:
    try:
        return freeze_backtest(root, spec)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None


def enqueue_native(store: Store, job_id: str, profile: str) -> dict[str, Any]:
    job = store.job(job_id, include_spec=True)
    current = store.queued_profile(job_id)
    files = _frozen_files(store.project.root, job["spec"]) if current is None and job["state"] == "prepared" else {}
    return store.enqueue(job["job_id"], job["input_sha256"], profile, {f"inputs/{name}": data for name, data in files.items()})


def operator_environment(*, worker: bool = False) -> dict[str, str]:
    env = _worker_environment(worker=worker)
    profiles = {"HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"}
    env.update({key: value for key, value in os.environ.items() if key.upper() in profiles})
    return env


def _remote_worker(work: Path, runner: list[str], action: str) -> subprocess.Popen[bytes]:
    binary = shutil.which(runner[0])
    if binary is None or (sys.platform == "win32" and Path(binary).suffix.lower() != ".exe"):
        raise ValidationError("The configured native runner command is unavailable.")
    options: dict[str, Any] = {
        "cwd": work, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        "env": operator_environment(),
    }
    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return subprocess.Popen([str(Path(binary).absolute()), *runner[1:], action], **options)


def _inputs(store: Store, job_id: str) -> dict[str, bytes]:
    return {record["path"].removeprefix("inputs/"): content for record, content in store.evidence(job_id)
            if record["path"].startswith("inputs/")}


def _launch(work: Path, marker: Path, runner: list[str] | None) -> subprocess.Popen[bytes] | None:
    if runner is not None and not mark_dispatch(marker, "transport"):
        return None
    try:
        return start_worker(work) if runner is None else _remote_worker(work, runner, "start")
    except (OSError, ValueError):
        if runner is None:
            mark_dispatch(marker, "launcher_failed")
        else:
            _atomic_write(marker, b"launcher_failed")
        return None


def _launch_failure(store: Store, job: dict[str, Any], work: Path, error: str, *,
                    expired_lease: str | None = None) -> dict[str, Any]:
    metadata = {"error": error, "failure_stage": "native_launch" if expired_lease is None else "native_execution"}
    partial: dict[str, bytes] = {}
    retain = False
    if expired_lease is not None:
        try:
            partial = interrupted_artifacts(work)
            manifest(partial, "result")
        except (OSError, ValidationError):
            retain = True
            partial = {}
            metadata["partial_evidence"] = "retained_in_workspace"
    record = encode_json({"job_id": job["job_id"], "input_sha256": job["input_sha256"], **metadata}).encode("ascii")
    outcome = NativeOutcome(False, metadata, {**partial, "result/launch-failure.json": record})
    try:
        return _archive_native(store, job, work, outcome, expired_lease=expired_lease, retain_work=retain)
    except StoreError:
        saved = store.result(job["job_id"])
        if saved["state"] in {"failed", "completed"}:
            return saved
        raise


def _reconcile_native(store: Store, job: dict[str, Any], work: Path, binary: str, runner: list[str] | None,
                      binding: tuple[str, str], *, first: bool, files: dict[str, bytes],
                      runner_reconciles: bool) -> dict[str, Any]:
    job_id, sha = job["job_id"], job["input_sha256"]
    marker = (work / "out" / LAUNCH_MARKER) if runner is None else (work / ".fse-transport-launch")
    terminal = work / "out" / "terminal.json"
    if terminal.is_file():
        return _recover(store, job, work)
    process = None
    with store.dispatch_guard(job_id, "native", binding, first=first, reconcile=runner_reconciles) as confirm_launch:
        if confirm_launch is not None:
            if not work.is_dir():
                with staged_work(work) as staging:
                    prepare_workspace(staging, job["spec"], files or _inputs(store, job_id), job_id, sha, binary)
            observed = dispatch_status(marker)
            if not terminal.is_file():
                if runner is not None and runner_reconciles and not first and observed != "launcher_failed":
                    process = _remote_worker(work, runner, "reconcile")
                elif observed is None:
                    process = _launch(work, marker, runner)
            witness = dispatched_process(observed)
            if process is not None or witness is not None or observed in {"transport", "started"}:
                pid = (process.pid if process is not None else witness) if runner is None else None
                confirm_launch(pid)
    failure = dispatch_status(marker) == "launcher_failed"
    if process is not None:
        code = wait_for_process(process, store, job_id, "native", binding)
        if code != 0 and runner is None and work.is_dir() and not terminal.is_file():
            with contextlib.suppress(FileNotFoundError):
                failure = mark_dispatch(marker, "launcher_failed")
    if failure:
        return _launch_failure(store, job, work, "launcher_failed")
    if runner and process is None and (work / "request.json").is_file() and not terminal.is_file():
        with contextlib.suppress(OSError, ValidationError):
            _remote_worker(work, runner, "collect").wait()
    recovered = _recover(store, job, work)
    if runner is None and recovered.get("receipt_pending"):
        expired = expired_dispatch(store, job_id, "native", binding, f"native-{job_id}", marker)
        if expired is not None:
            if terminal.is_file():
                return _recover(store, job, work)
            return _launch_failure(store, job, work, "worker_interrupted", expired_lease=expired.lease_id)
    return recovered


def run_backtest(store: Store, job_id: str, executable: str | None = None, *,
                 profile: str | None = None, runner: list[str] | None = None,
                 runner_reconciles: bool = False) -> dict[str, Any]:
    job = store.job(job_id, include_spec=True)
    job_id = job["job_id"]
    if job["state"] in {"completed", "failed"}:
        return store.result(job_id)
    capabilities = store.health()["capabilities"]
    if "queue" in capabilities and profile != store.queued_profile(job_id):
        raise StoreError("Use the job's configured worker route or a prepared local job.")
    work = store.project.work_path(job_id)
    if (work / "out" / "terminal.json").is_file():
        return _recover(store, job, work)
    recovering = job["state"] == "claimed"
    if not recovering and (job["state"] == "queued") != (profile is not None):
        raise StoreError("Use the job's configured worker route or a prepared local job.")
    if "backtest" not in capabilities:
        raise StoreError("Run fse init to add execution and archive tables to this existing store.")
    if runner is None:
        binary = shutil.which(executable or "freqtrade")
        if binary is None or (sys.platform == "win32" and Path(binary).suffix.lower() != ".exe"):
            if recovering:
                return _recover(store, job, work)
            raise ValidationError("Install Freqtrade or pass a native Freqtrade executable with --executable.")
        binary = str(Path(binary).resolve(strict=True))
    else:
        binary = executable or "freqtrade"
    binding = (workspace_hash(store.project), digest(encode_json([binary, runner, runner_reconciles])))
    files = {}
    claimed = False
    if not recovering:
        if profile is None:
            files = _frozen_files(store.project.root, job["spec"])
            archived = {f"inputs/{name}": data for name, data in files.items()}
            claimed = store.claim_backtest(job_id, job["input_sha256"], archived, dispatch=binding)
        else:
            claimed = store.claim_queued(job_id, job["input_sha256"], profile, dispatch=binding)
            if claimed:
                files = _inputs(store, job_id)
    if claimed or recovering or store.job(job_id)["state"] == "claimed":
        if not files and not work.is_dir() and store.job(job_id)["state"] == "claimed":
            files = _inputs(store, job_id)
        try:
            return _reconcile_native(store, job, work, binary, runner, binding,
                                     first=claimed, files=files, runner_reconciles=runner_reconciles)
        except (FileNotFoundError, FileExistsError) as exc:
            saved = store.result(job_id)
            if saved["state"] in {"completed", "failed"}:
                return saved
            raise ValidationError("The bound native workspace is unavailable. Restore it to resume the job.") from exc
    return store.result(job_id)


def verify_archive(store: Store, job_id: str, output: Path | None = None) -> dict[str, Any]:
    count, total = 0, 0
    if output is not None:
        output = output.parent.resolve(strict=True) / output.name
        if output.is_symlink() or output.exists():
            raise ValidationError("Restore requires a new output directory.")
    for record, content in store.evidence(job_id):
        if output is not None:
            if count == 0:
                output.mkdir(mode=0o700)
            path = record["path"]
            manifest({path: content}, path.split("/", 1)[0])
            destination = output / path
            if destination.resolve() != destination or not destination.is_relative_to(output):
                raise ValidationError("Restore path escaped the specified output directory.")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream:
                stream.write(content)
        count += 1
        total += record["size_bytes"]
    return {"job_id": job_id, "verified": True, "artifacts": count, "size_bytes": total}


def analysis_report(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_SPEC_BYTES:
        raise ValidationError("Analysis document exceeds 256 KiB.")
    report = exact_object(parse_json(raw), "input_sha256", "result_sha256", "summary", "findings")
    for field in ("input_sha256", "result_sha256"):
        if not isinstance(report[field], str) or not DIGEST.fullmatch(report[field]):
            raise ValidationError("Analysis needs the job's input and result SHA-256 digests.")
    if not isinstance(report["summary"], str) or not report["summary"].strip() or not isinstance(report["findings"], dict):
        raise ValidationError("Analysis needs a nonempty summary and an object containing its findings.")
    return report
