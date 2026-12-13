"""Export an explicitly allowlisted, read-only FSE web snapshot."""

from __future__ import annotations

import os
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from .spec import ValidationError, encode_json

MAX_WEB_FILE_BYTES = 256 * 1024 * 1024


def _atomic_json(path: Path, value: object) -> None:
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    payload = (encode_json(value) + "\n").encode("utf-8")
    if len(payload) > MAX_WEB_FILE_BYTES:
        raise ValidationError("Web export file exceeds 256 MiB.")
    if path.is_symlink():
        raise ValidationError("Web export refuses to replace a symbolic link.")
    fd, temporary = tempfile.mkstemp(prefix=".fse-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _pick(source: dict[str, Any], *names: str) -> dict[str, Any]:
    return {name: source[name] for name in names if name in source and source[name] is not None}


def export_snapshot(store: Any, directory: Path) -> dict[str, Any]:
    """Write per-job detail first and atomically publish overview.json last."""
    root = directory.expanduser().resolve()
    root.mkdir(mode=0o750, parents=True, exist_ok=True)
    jobs_dir = root / "jobs"
    if jobs_dir.is_symlink():
        raise ValidationError("Web export refuses a symbolic-link jobs directory.")
    jobs_dir.mkdir(mode=0o750, exist_ok=True)
    stored_tasks: list[dict[str, Any]] = []
    tasks: list[dict[str, Any]] = []
    overview_jobs: list[dict[str, Any]] = []
    event_records: list[dict[str, Any]] = []
    offset = 0
    while True:
        page = store.tasks(limit=200, offset=offset)
        stored_tasks.extend(page)
        if len(page) < 200:
            break
        offset += len(page)

    stored_events: list[dict[str, Any]] = []
    cursor = 0
    while True:
        page = store.events(after=cursor, limit=200)
        stored_events.extend(page.get("events", []))
        next_cursor = page.get("next_cursor", cursor)
        if not page.get("events") or next_cursor <= cursor:
            break
        cursor = next_cursor
    events_by_job: dict[str, list[dict[str, Any]]] = {}
    for event in stored_events:
        job_id = str(event.get("job_id", ""))
        events_by_job.setdefault(job_id, []).append({
            **_pick(event, "kind"),
            "at": event.get("created_at"), "stage": event.get("kind", "unknown"),
            "message": event.get("kind", "FSE event"),
        })

    for task_row in stored_tasks:
        task_name = task_row["task"]
        task_record = store.task(task_name)
        jobs = task_record.get("jobs", [])
        task_summary = {"task": task_name, **_pick(task_record, "goal")}
        if jobs:
            task_summary["state"] = jobs[-1].get("state", "unknown")
            task_summary["step"] = len(jobs)
        for job_row in jobs:
            job_id = str(job_row["job_id"])
            try:
                UUID(job_id)
            except ValueError:
                raise ValidationError("Store returned an invalid job identifier.") from None
            frozen = store.job(job_id, include_spec=True)
            spec = frozen.get("spec", {})
            result: dict[str, Any] = {}
            detailed: dict[str, Any] = {**_pick(frozen, "job_id", "task", "iteration", "state", "prepared_at")}
            if isinstance(spec, dict):
                for source, target in (("candidate", "version"),):
                    candidate = spec.get(source)
                    if isinstance(candidate, dict) and isinstance(candidate.get("version"), str):
                        detailed[target] = candidate["version"]
                baseline = spec.get("baseline")
                if isinstance(baseline, dict) and isinstance(baseline.get("version"), str):
                    detailed["parent"] = baseline["version"]
                execution = spec.get("execution")
                if isinstance(execution, dict) and isinstance(execution.get("kind"), str):
                    detailed["kind"] = execution["kind"]
                if isinstance(spec.get("hypothesis"), str):
                    detailed["hypothesis"] = spec["hypothesis"]
                if isinstance(spec.get("candidate"), dict) and isinstance(spec["candidate"].get("parameters"), dict):
                    detailed["parameters"] = spec["candidate"]["parameters"]
                scope = spec.get("scope")
                if isinstance(scope, dict):
                    detailed["window"] = _pick(scope, "start", "end")
            try:
                result = store.result(job_id)
            except (AttributeError, RuntimeError):
                result = {}
            if result.get("result") and isinstance(result["result"], dict):
                result = {**result, **result["result"]}
            native = result.get("native", {})
            if not isinstance(native, dict):
                native = {}
            statistics = native.get("statistics", {})
            if not isinstance(statistics, dict):
                statistics = {}
            metrics = {
                "net_usdt": statistics.get("profit_total_abs") if statistics.get("stake_currency") == "USDT" else None,
                "sharpe": statistics.get("sharpe"),
                "mdd_pct": statistics.get("max_drawdown_account"),
                "trades": statistics.get("total_trades"),
                "win_pct": statistics.get("winrate"),
                "cagr_pct": statistics.get("cagr"),
                "profit_factor": statistics.get("profit_factor"),
            }
            for key in ("mdd_pct", "win_pct", "cagr_pct"):
                if type(metrics.get(key)) in (int, float, Decimal):
                    metrics[key] *= 100
            for key in list(metrics):
                if metrics[key] is None:
                    del metrics[key]
            detailed.update(_pick(result, "validated", "ended_at", "error", "recovery", "decision"))
            detailed.update(_pick(native, "started_at", "ended_at", "error", "recovery"))
            detailed["metrics"] = metrics
            detailed["analysis"] = result.get("analysis", {}) if isinstance(result.get("analysis"), dict) else {}
            detailed.setdefault("parameters", {})
            detailed.setdefault("trade_rows", [])
            detailed.setdefault("equity", [])
            detailed.setdefault("epochs", [])
            detailed["events"] = events_by_job.get(job_id, [])
            _atomic_json(jobs_dir / f"{job_id}.json", detailed)
            summary = {
                "task": task_name, "job_id": job_id, "iteration": job_row.get("iteration"),
                "state": job_row.get("state", "unknown"), "prepared_at": job_row.get("prepared_at"),
                **_pick(detailed, "version", "parent", "kind", "stage", "started_at", "ended_at",
                        "validated", "fee", "window", "error", "recovery", "decision"),
                **metrics,
            }
            overview_jobs.append({key: val for key, val in summary.items() if val is not None})
        tasks.append(task_summary)

    job_tasks = {job["job_id"]: job["task"] for job in overview_jobs}
    event_records = [{
        **({"task": job_tasks[str(event.get("job_id", ""))]}
           if str(event.get("job_id", "")) in job_tasks else {}),
        **_pick(event, "job_id"), "at": event.get("created_at"),
        "stage": event.get("kind", "unknown"), "message": event.get("kind", "FSE event"),
    } for event in stored_events]

    overview = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "tasks": tasks,
        "jobs": overview_jobs,
        "events": event_records,
    }
    _atomic_json(root / "overview.json", overview)
    return {"directory": str(root), "tasks": len(tasks), "jobs": len(overview_jobs),
            "generated_at": overview["generated_at"]}
