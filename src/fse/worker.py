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
from .store import Store


def _command(value: Any) -> list[str]:
    if (not isinstance(value, list) or not value or any(not isinstance(arg, str) or "\0" in arg for arg in value)
            or not value[0]):
        raise ValidationError("Configure commands as a nonempty argument array.")
    return value


@dataclass(frozen=True)
class WorkerSettings:
    profile: str
    executable: str | None
    analysis: dict[str, Any] | None
    runner: list[str] | None = None
    runner_reconciles: bool = False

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
        optional = ("native_runner", "native_runner_reconciles")
        exact_object(fields, *required, *(key for key in optional if isinstance(fields, dict) and key in fields))
        profile = identifier(fields["profile"], "worker profile")
        executable = fields["freqtrade_executable"]
        if executable is not None and (not isinstance(executable, str) or not executable or "\0" in executable):
            raise ValidationError("Set a Freqtrade executable or null.")
        analysis = fields["analysis"]
        if analysis is not None:
            exact_object(analysis, "argv", "timeout_seconds")
            _command(analysis["argv"])
            deadline = analysis["timeout_seconds"]
            if type(deadline) is not int or not 1 <= deadline <= 86400:
                raise ValidationError("Set the analysis timeout to 1–86400 seconds.")
        runner = fields.get("native_runner")
        reconciles = fields.get("native_runner_reconciles", False)
        if type(reconciles) is not bool or (reconciles and runner is None):
            raise ValidationError("Runner reconciliation requires a configured idempotent native runner.")
        return cls(profile, executable, analysis, _command(runner) if runner is not None else None, reconciles)


def _analyze(store: Store, profile: str, job_id: str, settings: dict[str, Any]) -> dict[str, Any]:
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
    attempt = store.claim_auto_analysis(job_id, profile, recipe, workspace_sha256=workspace)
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
    saved = store.finish_auto_analysis(job_id, attempt_id, report=outcome.report, failure=outcome.failure,
                                       expired_lease=expired_lease)
    if work.exists() and work == store.project.analysis_work_path(job_id, attempt_id):
        with contextlib.suppress(OSError):
            shutil.rmtree(work)
    return {"job_id": job_id, "analysis_state": saved["state"], "analysis_id": saved["analysis_id"],
            "analysis_failure": saved["failure"]}


def work_once(store: Store, settings: WorkerSettings, *, native: bool = True, analysis: bool = True) -> dict[str, Any]:
    response: dict[str, Any] = {"profile": settings.profile}
    if native:
        job_id = store.next_queued(settings.profile)
        if job_id is not None:
            result = run_backtest(store, job_id, settings.executable, profile=settings.profile,
                                  runner=settings.runner, runner_reconciles=settings.runner_reconciles)
            response["native"] = {key: result[key] for key in ("job_id", "state", "result_sha256", "receipt_pending")
                                  if key in result}
    if analysis and settings.analysis is not None:
        job_id = store.next_queued(settings.profile, analysis=True)
        if job_id is not None:
            response["analysis"] = _analyze(store, settings.profile, job_id, settings.analysis)
    return response
