"""Run a configured research route and reconcile its automatic analysis."""

from __future__ import annotations

import contextlib
import shutil
from dataclasses import dataclass
from typing import Any

from .dispatch import (
    dispatch_status,
    dispatched_process,
    expired_dispatch,
    mark_dispatch,
    staged_work,
    wait_for_process,
    workspace_hash,
)
from .execution import run_backtest
from .spec import (
    MAX_SPEC_BYTES,
    ValidationError,
    digest,
    encode_json,
    exact_object,
    identifier,
    parse_json,
)
from .store import Store, StoreError


def _command(value: Any) -> list[str]:
    if (not isinstance(value, list) or not value or any(not isinstance(arg, str) or "\0" in arg for arg in value)
            or not value[0]):
        raise ValidationError("Configure commands as a nonempty argument array.")
    return value


def _callback(value: Any, label: str, *, continuation: bool = False) -> dict[str, Any] | None:
    if value is None:
        return None
    optional = ("require_analysis",) if continuation and isinstance(value, dict) and "require_analysis" in value else ()
    settings = exact_object(value, "argv", "timeout_seconds", *optional)
    _command(settings["argv"])
    deadline = settings["timeout_seconds"]
    if type(deadline) is not int or not 1 <= deadline <= 86400:
        raise ValidationError(f"Set the {label} timeout to 1–86400 seconds.")
    if continuation:
        required = settings.get("require_analysis", True)
        if type(required) is not bool:
            raise ValidationError("continuation.require_analysis must be boolean.")
        return {**settings, "require_analysis": required}
    return settings


@dataclass(frozen=True)
class WorkerSettings:
    profile: str
    executable: str | None
    analysis: dict[str, Any] | None
    runner: list[str] | None = None
    runner_reconciles: bool = False
    continuation: dict[str, Any] | None = None

    @classmethod
    def load(cls, store: Store) -> WorkerSettings:
        path = store.project.worker_settings_path()
        if not path.is_file():
            raise ValidationError("Configure .fse/worker.json before starting a worker.")
        with path.open("rb") as source:
            raw = source.read(MAX_SPEC_BYTES + 1)
        if len(raw) > MAX_SPEC_BYTES:
            raise ValidationError("Worker settings exceed 256 KiB.")
        fields = parse_json(raw)
        required = ("profile", "freqtrade_executable", "analysis")
        optional = ("native_runner", "native_runner_reconciles", "continuation")
        exact_object(fields, *required, *(key for key in optional if isinstance(fields, dict) and key in fields))
        profile = identifier(fields["profile"], "worker profile")
        executable = fields["freqtrade_executable"]
        if executable is not None and (not isinstance(executable, str) or not executable or "\0" in executable):
            raise ValidationError("Set a Freqtrade executable or null.")
        analysis = _callback(fields["analysis"], "analysis")
        continuation = _callback(fields.get("continuation"), "continuation", continuation=True)
        runner = fields.get("native_runner")
        reconciles = fields.get("native_runner_reconciles", False)
        if type(reconciles) is not bool or (reconciles and runner is None):
            raise ValidationError("Runner reconciliation requires a configured idempotent native runner.")
        return cls(profile, executable, analysis, _command(runner) if runner is not None else None,
                   reconciles, continuation)


def _analyze(store: Store, profile: str, job_id: str, settings: dict[str, Any], *,
             retry_interrupted: bool = False) -> dict[str, Any]:
    from .analysis_runner import (
        LAUNCH_MARKER,
        AnalysisOutcome,
        collect_analysis,
        prepare_analysis,
        start_analysis,
    )

    job = store.job(job_id, include_spec=True)
    result = store.result(job_id)
    recipe = digest(encode_json(settings))
    workspace = workspace_hash(store.project)
    attempt = store.claim_auto_analysis(job_id, profile, recipe, workspace_sha256=workspace,
                                        retry_interrupted=retry_interrupted)
    attempt_id = attempt["attempt_id"]
    work = store.project.analysis_work_path(job_id, attempt_id)
    if attempt["state"] != "claimed":
        return {"job_id": job_id, "analysis_state": attempt["state"], "analysis_id": attempt["analysis_id"]}
    marker = work / LAUNCH_MARKER
    process = None
    binding = (workspace, recipe)
    with store.dispatch_guard(job_id, "analysis", binding, first=attempt["acquired"]) as confirm_launch:
        if confirm_launch is not None and not (work / "terminal.json").is_file():
            if not work.is_dir():
                with staged_work(work) as staging:
                    prepare_analysis(staging, job, result, settings["argv"], settings["timeout_seconds"], attempt_id)
            observed = dispatch_status(marker)
            if observed is None:
                try:
                    process = start_analysis(work)
                except (OSError, ValueError):
                    mark_dispatch(marker, "launcher_failed")
            witness = dispatched_process(observed)
            if process is not None or witness is not None or observed == "started":
                confirm_launch(process.pid if process is not None else witness)
    if process is not None:
        code = wait_for_process(process, store, job_id, "analysis", binding)
        if code != 0 and work.is_dir() and not (work / "terminal.json").is_file():
            with contextlib.suppress(FileNotFoundError):
                mark_dispatch(marker, "launcher_failed")
    try:
        outcome = collect_analysis(work, job, result, attempt_id, attempt["recipe_sha256"])
    except FileNotFoundError:
        outcome = None
    if outcome is None and dispatch_status(marker) == "launcher_failed":
        outcome = AnalysisOutcome(None, "launcher_failed")
    expired_lease = None
    if outcome is None:
        expired = expired_dispatch(store, job_id, "analysis", binding, f"analysis-{attempt_id}", marker)
        if expired is not None:
            outcome = collect_analysis(work, job, result, attempt_id, attempt["recipe_sha256"])
            if outcome is None:
                outcome = AnalysisOutcome(None, "worker_interrupted")
                expired_lease = expired.lease_id
    if outcome is None:
        current = store.claim_auto_analysis(job_id, profile, recipe)
        return {"job_id": job_id, "analysis_state": current["state"], "analysis_id": current.get("analysis_id")}
    try:
        saved = store.finish_auto_analysis(job_id, attempt_id, report=outcome.report, failure=outcome.failure,
                                           expired_lease=expired_lease)
    except StoreError:
        saved = store.claim_auto_analysis(job_id, profile, recipe)
        if not retry_interrupted or outcome.failure != "worker_interrupted" or saved["attempt_id"] == attempt_id:
            raise
    if work.exists() and work == store.project.analysis_work_path(job_id, attempt_id):
        with contextlib.suppress(OSError):
            shutil.rmtree(work)
    return {"job_id": job_id, "analysis_state": saved["state"], "analysis_id": saved["analysis_id"],
            "analysis_failure": saved["failure"]}


def work_once(store: Store, settings: WorkerSettings, *, native: bool = True, analysis: bool = True,
              continuation: bool = True) -> dict[str, Any]:
    from .loop import advance_loops, pause_native_error, reconcile_local_claim

    response: dict[str, Any] = {"profile": settings.profile}
    if native:
        job_id = store.next_queued(settings.profile)
        result = None
        if job_id is not None:
            try:
                result = run_backtest(store, job_id, settings.executable, profile=settings.profile,
                                      runner=settings.runner, runner_reconciles=settings.runner_reconciles)
            except ValidationError as exc:
                if not pause_native_error(store, settings.profile, job_id, exc):
                    raise
        elif settings.continuation is not None:
            result = reconcile_local_claim(store, settings)
        if result is not None:
            response["native"] = {key: result[key] for key in
                                   ("job_id", "state", "result_sha256", "receipt_pending", "execution")
                                  if key in result}
    if analysis and settings.analysis is not None:
        job_id = store.next_queued(settings.profile, analysis=True)
        if job_id is not None:
            response["analysis"] = _analyze(store, settings.profile, job_id, settings.analysis)
    if continuation and settings.continuation is not None:
        advanced = advance_loops(store, settings)
        if advanced:
            response["loops"] = advanced
    return response
