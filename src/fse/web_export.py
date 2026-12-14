"""Export an explicitly allowlisted, read-only FSE web snapshot."""

from __future__ import annotations

import os
import math
import hashlib
import tempfile
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from .spec import ValidationError, encode_json

MAX_WEB_FILE_BYTES = 256 * 1024 * 1024


def _safe_budget(value: Any, depth: int = 0) -> Any:
    """Keep loop budgets numeric and bounded before they reach a public snapshot."""
    if depth > 4:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, Decimal)):
        return value if math.isfinite(float(value)) else None
    if isinstance(value, dict):
        return {
            key: clean
            for key, item in value.items()
            if isinstance(key, str)
            and len(key) <= 60
            and key.replace("_", "").replace("-", "").isalnum()
            and not any(word in key.lower() for word in ("secret", "password", "key"))
            and (clean := _safe_budget(item, depth + 1)) is not None
        }
    return None


def _stage(spec: Any) -> str | None:
    if not isinstance(spec, dict):
        return None
    for key in ("research_stage", "plan_stage", "stage", "phase"):
        value = spec.get(key)
        if isinstance(value, str):
            normalized = "".join(ch for ch in value.lower() if ch.isalpha())
            aliases = {
                "train": "training", "training": "training",
                "study": "study", "research": "study",
                "acceptance": "acceptance", "validation": "acceptance",
                "search": "search", "hyperopt": "search",
                "extension": "extension", "extend": "extension",
            }
            if normalized in aliases:
                return aliases[normalized]
    execution = spec.get("execution")
    return "search" if isinstance(execution, dict) and execution.get("kind") == "hyperopt" else None


def _fee(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return f"{number * 100:.6f}".rstrip("0").rstrip(".") + "%"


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
    event_cursor = max((int(event.get("cursor", 0)) for event in stored_events), default=0)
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
        loop = store.loop_get(task_name) or {}
        if jobs:
            task_summary["state"] = jobs[-1].get("state", "unknown")
            task_summary["step"] = len(jobs)
        for key, aliases in {
            "state": ("state",),
            "phase": ("phase",),
            "step": ("step",),
            "next_action": ("next_action",),
            "pause_reason": ("pause_reason", "paused_reason"),
            "deadline": ("deadline", "expires_at"),
            "budget_remaining": ("budget_remaining", "authorized_budget_remaining", "remaining_budget"),
        }.items():
            value = next((loop[name] for name in aliases if loop.get(name) is not None), None)
            if key == "budget_remaining":
                value = _safe_budget(value)
            elif key == "deadline" and isinstance(value, str):
                try:
                    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                    value = parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")
                except ValueError:
                    value = None
            elif key in {"state", "phase", "next_action", "pause_reason"} and isinstance(value, str):
                value = value[:1000]
            if value is not None:
                task_summary[key] = value
        # Built-in stores persist the wait identity, while the CLI derives the phase on read.
        if loop.get("state") == "active" and loop.get("awaiting_request_sha256"):
            task_summary.update(phase="awaiting_response", next_action="verify_response")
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
                    detailed["baseline"] = baseline["version"]
                candidate = spec.get("candidate")
                if isinstance(candidate, dict) and isinstance(candidate.get("parent"), str):
                    detailed["parent"] = candidate["parent"]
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
                detailed["stage"] = _stage(spec)
                execution = spec.get("execution")
                options = execution.get("options") if isinstance(execution, dict) else None
                if isinstance(options, dict):
                    detailed["fee"] = _fee(options.get("fee"))
            try:
                result = store.result(job_id)
            except (AttributeError, RuntimeError):
                result = {}
            try:
                archive = store.archive(job_id)
            except (AttributeError, RuntimeError):
                archive = []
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
            detailed.update(_pick(result, "started_at", "ended_at"))
            detailed["metrics"] = metrics
            if metrics:
                detailed["metrics_basis"] = "native_fse_result"
            artifacts = []
            for item in archive if isinstance(archive, list) else []:
                digest = item.get("sha256") if isinstance(item, dict) else None
                size = item.get("size_bytes") if isinstance(item, dict) else None
                if (isinstance(digest, str) and len(digest) == 64
                        and all(ch in "0123456789abcdef" for ch in digest.lower())
                        and type(size) is int and 0 <= size <= MAX_WEB_FILE_BYTES):
                    name = str(item.get("path", "")).rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
                    artifacts.append({"kind": name.rsplit(".", 1)[-1][:24] if "." in name else "artifact",
                                      "sha256": digest.lower(), "size_bytes": size})
            detailed["receipt"] = {
                "input_sha256": frozen.get("input_sha256"),
                "result_sha256": result.get("result_sha256"),
                "analysis_ids": [x.get("analysis_id") for x in result.get("analyses", [])
                                 if isinstance(x, dict) and isinstance(x.get("analysis_id"), str)],
                "artifacts": artifacts,
            }
            detailed["analysis"] = result.get("analysis", {}) if isinstance(result.get("analysis"), dict) else {}
            detailed.setdefault("parameters", {})
            detailed.setdefault("trade_rows", [])
            detailed.setdefault("equity", [])
            detailed.setdefault("epochs", [])
            detailed["events"] = events_by_job.get(job_id, [])
            detailed["job_revision"] = hashlib.sha256(encode_json(detailed).encode("utf-8")).hexdigest()
            _atomic_json(jobs_dir / f"{job_id}.json", detailed)
            summary = {
                "task": task_name, "job_id": job_id, "iteration": job_row.get("iteration"),
                "state": job_row.get("state", "unknown"), "prepared_at": job_row.get("prepared_at"),
                **_pick(detailed, "version", "parent", "baseline", "kind", "stage", "metrics_basis", "started_at", "ended_at",
                        "validated", "fee", "window", "error", "recovery", "decision", "job_revision"),
                **metrics,
            }
            overview_jobs.append({key: val for key, val in summary.items() if val is not None})
        project_root = getattr(getattr(store, "project", None), "root", None)
        if isinstance(project_root, Path):
            from .discovery import status

            discovery = status(project_root, task_name)
            if discovery:
                task_summary["policy"] = {"discovery": discovery}
        tasks.append(task_summary)

    job_tasks = {job["job_id"]: job["task"] for job in overview_jobs}
    event_records = [{
        **({"task": job_tasks[str(event.get("job_id", ""))]}
           if str(event.get("job_id", "")) in job_tasks else {}),
        **_pick(event, "job_id"), "at": event.get("created_at"),
        "stage": event.get("kind", "unknown"), "message": event.get("kind", "FSE event"),
    } for event in stored_events]

    # This records event-stream stability, not a transactional database snapshot.
    tail = store.events(after=event_cursor, limit=1)
    consistent = not bool(tail.get("events"))

    snapshot_id = hashlib.sha256(encode_json({
        "tasks": tasks, "jobs": overview_jobs, "events": event_records,
    }).encode("utf-8")).hexdigest()
    overview = {
        "schema_version": 1,
        "snapshot_id": snapshot_id,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "tasks": tasks,
        "jobs": overview_jobs,
        "events": event_records,
        "snapshot": {
            "consistent": consistent,
            "event_cursor": event_cursor,
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        },
    }
    _atomic_json(root / "overview.json", overview)
    return {"directory": str(root), "tasks": len(tasks), "jobs": len(overview_jobs),
            "generated_at": overview["generated_at"]}
