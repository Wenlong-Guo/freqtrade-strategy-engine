"""Persist a local native run and reconcile its terminal receipt."""

from __future__ import annotations

import contextlib
import operator
import os
import shutil
import subprocess
import sys
import time
from datetime import UTC, datetime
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
REMOTE_PROGRESS = ".fse-progress.json"
RECEIPT_READY = ".fse-receipt-ready.json"
COUNTERS = ("epochs", "total", "workers", "cpu_pct", "memory_mb", "eta_seconds")


def _progress(store: Store, job: dict[str, Any], phase: str, *, status: str = "running",
              failure: str | None = None, retryable: bool | None = None, attempt: int | None = None,
              retry_after_epoch: int | None = None, retry_source: str | None = None,
              counters: dict[str, Any] | None = None) -> dict[str, Any]:
    record: dict[str, Any] = {"phase": phase, "status": status,
                              "updated_at": datetime.now(UTC).isoformat(timespec="seconds")}
    if failure is not None:
        record["failure"] = failure
    if retryable is not None:
        record["retryable"] = retryable
    if attempt is not None:
        record["attempt"] = attempt
    if retry_after_epoch is not None:
        record["retry_after_epoch"] = retry_after_epoch
    if retry_source is not None:
        record["retry_source"] = retry_source
    if counters:
        record.update(counters)
    try:
        previous = store.job_progress(job["job_id"]) or {}
        for key in COUNTERS:
            if key not in record and key in previous:
                record[key] = previous[key]
        if status not in {"waiting", "verifying"} and "attempt" not in record and "attempt" in previous:
            record["attempt"] = previous["attempt"]
        return store.update_job_progress(job["job_id"], job["input_sha256"], record)
    except StoreError:
        saved = store.result(job["job_id"])
        if saved["state"] in {"completed", "failed"}:
            return record
        # Old stores remain readable; initialize upgrades them to durable progress support.
        if store.health()["schema_version"] < 7:
            return record
        raise


def _read_remote_progress(path: Path, job_id: str, input_sha256: str) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or path.resolve() != path:
            raise ValidationError("Remote progress must be a regular file in the bound job workspace.")
        with path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            if size > 64 * 1024:
                raise ValidationError("Remote progress document exceeds 64 KiB.")
            raw = source.read(size + 1)
            if len(raw) != size:
                raise ValidationError("Remote progress document changed while being read.")
    except FileNotFoundError:
        return None
    value = parse_json(raw)
    allowed = {"schema_version", "job_id", "input_sha256", "phase", "status", "failure", "retryable", "attempt",
               "retry_after_epoch", "updated_at", "failure_history", *COUNTERS}
    failure_kinds = {"remote_unavailable", "remote_command_failed", "remote_rejected", "receipt_unavailable",
                     "receipt_rejected", "receipt_invalid", "receipt_retry_exhausted", "checksum_mismatch",
                     "capacity_exceeded", "invalid_receipt", "worker_interrupted"}
    history = value.get("failure_history", []) if isinstance(value, dict) else []
    if (not isinstance(value, dict) or set(value) - allowed or value.get("schema_version") != 1
            or value.get("job_id") != job_id or value.get("input_sha256") != input_sha256
            or value.get("phase") not in {"native_dispatch", "native_execution", "receipt_collection", "archiving"}
            or value.get("status") not in {"submitting", "running", "waiting", "receiving", "retry_wait", "blocked",
                                           "receipt_ready", "failed"}
            or ("failure" in value and value["failure"] not in failure_kinds)
            or not isinstance(history, list) or len(history) > 20
            or any(not isinstance(item, dict) or set(item) - {"phase", "status", "failure", "attempt", "updated_at"}
                   or item.get("phase") not in {"native_dispatch", "native_execution", "receipt_collection", "archiving"}
                   or item.get("status") not in {"retry_wait", "blocked"}
                   or item.get("failure") not in failure_kinds
                   for item in history)
            or ("attempt" in value and (type(value["attempt"]) is not int or not 1 <= value["attempt"] <= 2**31 - 1))
            or ("retry_after_epoch" in value and (type(value["retry_after_epoch"]) is not int
                                                    or value["retry_after_epoch"] < 0))
            or ("updated_at" in value and (not isinstance(value["updated_at"], str) or len(value["updated_at"]) > 64))
            or ("retryable" in value and type(value["retryable"]) is not bool)
            or any(key in value and (type(value[key]) is not int or value[key] < 0)
                   for key in ("epochs", "total", "workers", "eta_seconds"))
            or any(key in value and value[key] > 2**31 - 1 for key in ("epochs", "total", "eta_seconds"))
            or ("workers" in value and value["workers"] > 1024)
            or any(key in value and (type(value[key]) not in (int, Decimal) or not Decimal(value[key]).is_finite()
                                     or value[key] < 0 or value[key] > 2**31 - 1)
                   for key in ("cpu_pct", "memory_mb"))
            or ("cpu_pct" in value and value["cpu_pct"] > 100)):
        raise ValidationError("Remote progress document is malformed or contains unsafe fields.")
    return {key: value[key] for key in ("phase", "status", "failure", "retryable", "attempt",
                                        "retry_after_epoch", "updated_at", "failure_history", *COUNTERS)
            if key in value}


def _receipt_ready(path: Path, job_id: str, input_sha256: str) -> bool:
    try:
        if path.is_symlink() or path.resolve() != path:
            return False
        with path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            if size > 4096:
                return False
            raw = source.read(size + 1)
            if len(raw) != size:
                return False
        marker = parse_json(raw)
    except (FileNotFoundError, OSError, ValidationError):
        return False
    return (isinstance(marker, dict) and set(marker) == {"schema_version", "job_id", "input_sha256"}
            and marker["schema_version"] == 1 and marker["job_id"] == job_id
            and marker["input_sha256"] == input_sha256)


def _block_collection(store: Store, job: dict[str, Any], work: Path, reason: str) -> dict[str, Any]:
    progress = _progress(store, job, "receipt_collection", status="blocked", failure=reason, retryable=False)
    local_progress = {key: progress[key] for key in ("phase", "status", "failure", "retryable", "attempt",
                                                       "updated_at", "failure_history", *COUNTERS)
                      if key in progress}
    _atomic_write(work / REMOTE_PROGRESS, encode_json({"schema_version": 1, "job_id": job["job_id"],
                                                        "input_sha256": job["input_sha256"], **local_progress})
                  .encode("ascii"))
    return {**store.result(job["job_id"]), "receipt_pending": True, "execution": progress,
            "work_retained": work.exists()}


def _schedule_retry(store: Store, job: dict[str, Any], phase: str, failure: str, *,
                    retry_source: str | None = None) -> bool:
    previous = store.job_progress(job["job_id"]) or {}
    attempt = previous.get("attempt", 0) + 1
    if attempt > 3:
        return False
    delay = (30, 120, 300)[attempt - 1]
    _progress(store, job, phase, status="retry_wait", failure=failure, retryable=True, attempt=attempt,
              retry_after_epoch=int(time.time()) + delay, retry_source=retry_source)
    return True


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
                    expired_lease: str | None = None, failure_stage: str | None = None) -> dict[str, Any]:
    metadata = {"error": error, "failure_stage": failure_stage or
                ("native_launch" if expired_lease is None else "native_execution"), "retryable": False}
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
    remote_progress_path = work / REMOTE_PROGRESS
    ready_marker = work / RECEIPT_READY
    saved_progress = store.job_progress(job_id)
    remote_progress = None
    if runner is not None and remote_progress_path.exists():
        try:
            remote_progress = _read_remote_progress(remote_progress_path, job_id, sha)
        except ValidationError:
            return _block_collection(store, job, work, "receipt_invalid")
    is_blocked = ((saved_progress is not None and saved_progress.get("status") == "blocked")
                  or (remote_progress is not None and remote_progress.get("status") == "blocked"))
    if is_blocked:
        ready_in_progress = remote_progress is not None and remote_progress.get("status") == "receipt_ready"
        ready_in_marker = _receipt_ready(ready_marker, job_id, sha)
        if not (ready_in_progress or ready_in_marker):
            return {**store.result(job_id), "receipt_pending": True, "execution": saved_progress,
                    "work_retained": work.exists()}
        # Supersede the stale blocked adapter state before consuming its one-shot
        # recovery marker. A restart can recover from either write boundary.
        ready = {"schema_version": 1, "job_id": job_id, "input_sha256": sha,
                 "phase": "receipt_collection", "status": "receiving", "retryable": True}
        _atomic_write(remote_progress_path, encode_json(ready).encode("ascii"))
        remote_progress = None
        _progress(store, job, "receipt_collection", status="receiving", retryable=True)
        if ready_in_marker:
            with contextlib.suppress(FileNotFoundError):
                ready_marker.unlink()
        saved_progress = store.job_progress(job_id)
    if terminal.is_file():
        _progress(store, job, "archiving")
        try:
            return _recover(store, job, work)
        except ValidationError:
            return _block_collection(store, job, work, "receipt_invalid")
    if (saved_progress and saved_progress.get("status") == "retry_wait"
            and saved_progress.get("retryable") is True
            and saved_progress.get("retry_after_epoch", 0) > int(time.time())):
        return {**store.result(job_id), "receipt_pending": True}
    retry_native_dispatch = bool(saved_progress and saved_progress.get("phase") == "native_dispatch"
                                 and saved_progress.get("retry_source") == "fse_unaccepted")
    if runner is not None:
        if remote_progress is not None:
            _progress(store, job, remote_progress["phase"], status=remote_progress["status"],
                      failure=remote_progress.get("failure"), retryable=remote_progress.get("retryable"),
                      attempt=remote_progress.get("attempt"),
                      retry_after_epoch=remote_progress.get("retry_after_epoch"),
                      counters={key: remote_progress[key] for key in COUNTERS if key in remote_progress})
            if (remote_progress["phase"] == "receipt_collection"
                    and remote_progress["status"] in {"blocked", "failed"}
                    and remote_progress.get("retryable") is not True):
                reason = remote_progress.get("failure")
                return _block_collection(store, job, work,
                                         reason if reason in {"receipt_rejected", "receipt_invalid"} else "receipt_invalid")
    process = None
    remote_action = None
    with store.dispatch_guard(job_id, "native", binding, first=first, reconcile=runner_reconciles,
                              retry=retry_native_dispatch) as confirm_launch:
        if confirm_launch is not None:
            if not work.is_dir():
                with staged_work(work) as staging:
                    prepare_workspace(staging, job["spec"], files or _inputs(store, job_id), job_id, sha, binary)
            observed = dispatch_status(marker)
            if not terminal.is_file():
                if runner is not None and runner_reconciles and not first and observed != "launcher_failed":
                    remote_action = "reconcile"
                    process = _remote_worker(work, runner, "reconcile")
                elif observed is None or retry_native_dispatch:
                    if retry_native_dispatch:
                        with contextlib.suppress(FileNotFoundError):
                            marker.unlink()
                    remote_action = "start" if runner is not None else None
                    process = _launch(work, marker, runner)
            witness = dispatched_process(observed)
            if process is not None or witness is not None or observed in {"transport", "started"}:
                pid = (process.pid if process is not None else witness) if runner is None else None
                confirm_launch(pid)
    if process is not None and remote_action != "reconcile":
        _progress(store, job, "native_dispatch" if dispatch_status(marker) == "transport" else "native_execution",
                  status="submitting" if dispatch_status(marker) == "transport" else "running")
    failure = dispatch_status(marker) == "launcher_failed"
    if process is not None:
        code = wait_for_process(process, store, job_id, "native", binding)
        if code != 0 and work.is_dir() and not terminal.is_file():
            if runner is None:
                with contextlib.suppress(FileNotFoundError):
                    failure = mark_dispatch(marker, "launcher_failed")
            elif code == 10 and dispatch_status(marker) == "transport":
                # Adapter contract: exit 10 guarantees no native submit was accepted.
                with contextlib.suppress(FileNotFoundError):
                    marker.unlink()
                if not _schedule_retry(store, job, "native_dispatch", "remote_unavailable",
                                       retry_source="fse_unaccepted"):
                    return _launch_failure(store, job, work, "remote_unavailable", failure_stage="native_dispatch")
                return {**store.result(job_id), "receipt_pending": True}
            elif code == 65 and remote_action == "reconcile":
                return _block_collection(store, job, work, "receipt_invalid")
            elif code == 20:
                if remote_action == "start":
                    return _launch_failure(store, job, work, "remote_rejected", failure_stage="native_dispatch")
                return _block_collection(store, job, work, "receipt_rejected")
            elif runner is not None:
                if not _schedule_retry(store, job, "native_execution", "remote_command_failed"):
                    return _block_collection(store, job, work, "receipt_retry_exhausted")
                return {**store.result(job_id), "receipt_pending": True}
    if failure:
        return _launch_failure(store, job, work, "launcher_failed")
    if runner and process is None and (work / "request.json").is_file() and not terminal.is_file():
        _progress(store, job, "receipt_collection", status="receiving")
        try:
            collect_process = _remote_worker(work, runner, "collect")
            collect_code = collect_process.wait()
        except (OSError, ValueError):
            collect_code = 10
        if collect_code == 65:
            return _block_collection(store, job, work, "receipt_invalid")
        if collect_code == 20:
            return _block_collection(store, job, work, "receipt_rejected")
        if collect_code != 0:
            if not _schedule_retry(store, job, "receipt_collection", "receipt_unavailable"):
                return _block_collection(store, job, work, "receipt_retry_exhausted")
            return {**store.result(job_id), "receipt_pending": True}
        try:
            remote_progress = _read_remote_progress(remote_progress_path, job_id, sha)
        except ValidationError:
            return _block_collection(store, job, work, "receipt_invalid")
        if remote_progress is not None:
            _progress(store, job, remote_progress["phase"], status=remote_progress["status"],
                      failure=remote_progress.get("failure"), retryable=remote_progress.get("retryable"),
                      attempt=remote_progress.get("attempt"),
                      retry_after_epoch=remote_progress.get("retry_after_epoch"),
                      counters={key: remote_progress[key] for key in COUNTERS if key in remote_progress})
            if (remote_progress["phase"] == "receipt_collection"
                    and remote_progress["status"] in {"blocked", "failed"}
                    and remote_progress.get("retryable") is not True):
                reason = remote_progress.get("failure")
                return _block_collection(store, job, work,
                                         reason if reason in {"receipt_rejected", "receipt_invalid"} else "receipt_invalid")
    _progress(store, job, "receipt_collection", status="verifying")
    try:
        recovered = _recover(store, job, work)
    except ValidationError:
        return _block_collection(store, job, work, "receipt_invalid")
    if recovered.get("receipt_pending"):
        _progress(store, job, "native_execution", status="waiting", retryable=True)
        recovered["execution"] = store.job_progress(job_id)
    elif recovered.get("state") == "failed":
        recovered["execution"] = {"phase": recovered.get("native", {}).get("failure_stage", "native_execution"),
                                  "status": "failed", "failure": recovered.get("native", {}).get("error"),
                                  "retryable": False}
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
