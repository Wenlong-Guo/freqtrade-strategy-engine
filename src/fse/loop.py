"""Resume project-authorized research waves through the native job queue."""

from __future__ import annotations

import hashlib
import tempfile
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .analysis_runner import MAX_REQUEST_BYTES, _command
from .execution import _frozen_files, run_backtest, verify_archive
from .grants import allocate_granted, granted_remaining
from .loop_history import verify_external
from .spec import (
    DIGEST,
    MAX_SPEC_BYTES,
    Spec,
    ValidationError,
    digest,
    encode_json,
    exact_object,
    identifier,
    parse_json,
    validate_candidate,
    validate_contract,
)
from .store import Store

if TYPE_CHECKING:
    from .worker import WorkerSettings

BUDGET = ("jobs", "hyperopt_epochs", "new_candidates")
TERMINAL = {"completed", "failed"}
RECONCILABLE_FAILURES = {"command_failed", "timed_out"}
START_FIELDS = ("schema_version", "task", "version", "budget")
EXTERNAL_FIELDS = ("external", "contract", "candidate", "hypothesis")


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 4000 or "\0" in value:
        raise ValidationError(f"{name} must be nonempty text of at most 4000 characters.")
    return value


def _remaining(record: dict[str, Any], *, now: int | None = None) -> dict[str, int]:
    budget, spent = record["budget"], record["spent"]
    remaining = {key: budget[key] - spent[key] for key in BUDGET}
    remaining["hyperopt_epochs"] += granted_remaining(record, now=now)
    return remaining


def _input(raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_SPEC_BYTES:
        raise ValidationError("Loop input exceeds 256 KiB.")
    data = parse_json(raw)
    external = isinstance(data, dict) and "external" in data
    exact_object(data, *START_FIELDS, *(EXTERNAL_FIELDS if external else ("jobs",)))
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValidationError("Unsupported loop schema_version.")
    identifier(data["task"], "loop task")
    _text(data["version"], "version")
    budget = exact_object(data["budget"], *BUDGET)
    limits = dict(zip(BUDGET, (1000, 2**31 - 1, 1000), strict=True))
    if any(type(value) is not int or not 0 <= value <= limits[key] for key, value in budget.items()):
        raise ValidationError("Loop budgets must be nonnegative integers within supported limits.")
    return data


def _job(store: Store, ref: dict[str, Any], task: str, version: str) -> dict[str, Any]:
    job = store.job(ref["job_id"], include_spec=True)
    if (
        job["task"] != task or job["spec"]["candidate"]["version"] != version
        or job["input_sha256"] != ref["input_sha256"]
    ):
        raise ValidationError("The archived job does not match the loop task, version and input hash.")
    return job


def _verified_result(store: Store, job: dict[str, Any]) -> dict[str, Any]:
    result = store.result(job["job_id"])
    if (
        result["job_id"] != job["job_id"] or result["input_sha256"] != job["input_sha256"]
        or result["state"] != job["state"] or (job["state"] == "completed" and result.get("validated") is not True)
        or "result_sha256" not in result
    ):
        raise ValidationError("The archived result does not match its frozen job.")
    verify_archive(store, job["job_id"])
    return result


def _analysis(store: Store, job_id: str, result: dict[str, Any], ref: dict[str, Any]) -> dict[str, Any] | None:
    attempt = result.get("automatic_analysis", {})
    reports = result["analyses"]
    selected = ref.get("analysis_id") or attempt.get("analysis_id") or (reports[0]["analysis_id"] if reports else None)
    if selected is None:
        return None
    report = store.analysis(job_id, selected)["report"]
    if report["input_sha256"] != result["input_sha256"] or report["result_sha256"] != result["result_sha256"]:
        raise ValidationError("The archived analysis does not match its frozen job and result.")
    return {"analysis_id": selected, "report": report}


def _local_anchor(store: Store, data: dict[str, Any], *, latest: bool) -> dict[str, Any]:
    refs = data["jobs"]
    if not isinstance(refs, list) or not refs or len(refs) > 1000:
        raise ValidationError("Select the original job identities to resume.")
    for ref in refs:
        exact_object(ref, "job_id", "input_sha256",
                     *(("analysis_id",) if isinstance(ref, dict) and "analysis_id" in ref else ()))
        _text(ref["job_id"], "job ID")
        if any(not isinstance(ref[key], str) or not DIGEST.fullmatch(ref[key]) for key in ref if key != "job_id"):
            raise ValidationError("Job and analysis bindings require SHA-256 digests.")
    task = store.task(data["task"])
    jobs = [_job(store, ref, data["task"], data["version"]) for ref in refs]
    source = jobs[-1]["spec"]
    selected = [job["iteration"] for job in jobs]
    if selected != list(range(selected[0], selected[0] + len(selected))) or (
        latest and selected[-1] != task["jobs"][-1]["iteration"]
    ):
        raise ValidationError("Resume the most recent jobs in their original iteration order.")
    if any(job["spec"]["candidate"] != source["candidate"] for job in jobs):
        raise ValidationError("The selected jobs must belong to one frozen candidate.")
    for ref, job in zip(refs, jobs, strict=True):
        if job["state"] in TERMINAL:
            _analysis(store, job["job_id"], _verified_result(store, job), ref)
        elif "analysis_id" in ref:
            raise ValidationError("Only a terminal job can have a saved analysis.")
    previous = task["jobs"][:selected[0] - 1]
    previous_versions = [store.job(item["job_id"], include_spec=True)["spec"]["candidate"]["version"] for item in previous]
    return {
        "contract": task["contract"], "candidate": source["candidate"], "hypothesis": source["hypothesis"],
        "next_iteration": jobs[-1]["iteration"] + 1, "jobs": refs,
        "versions": list(dict.fromkeys([*previous_versions, data["version"]])),
        "prior_jobs": [{"job_id": item["job_id"], "input_sha256": item["input_sha256"]} for item in previous],
    }


def _anchor(root: Path, data: dict[str, Any], store: Store | None, *, latest: bool = True) -> dict[str, Any]:
    if "external" not in data:
        if store is None:
            raise ValidationError("An FSE store is required to check local job identities.")
        return _local_anchor(store, data, latest=latest)
    external = verify_external(root, data["external"])
    contract = validate_contract(data["contract"])
    candidate = validate_candidate(data["candidate"])
    if contract["task"] != data["task"] or external["source"]["version"] != data["version"] or candidate["version"] != data["version"]:
        raise ValidationError("The loop task or candidate version differs from the historical binding.")
    return {
        "contract": contract, "candidate": candidate, "hypothesis": _text(data["hypothesis"], "hypothesis"),
        "next_iteration": 1, "jobs": [], "versions": [data["version"]], "prior_jobs": [],
        "external": external["source"],
    }


def preflight(root: Path, raw: bytes, store: Store | None = None, *, external_only: bool = False) -> dict[str, Any]:
    if external_only:
        if len(raw) > MAX_SPEC_BYTES:
            raise ValidationError("External evidence reference exceeds 256 KiB.")
        checked = verify_external(root, parse_json(raw))
        return {"verified": True, "read_only": True, "source": checked["source"]}
    data = _input(raw)
    anchor = _anchor(root, data, store, latest=False)
    return {"verified": True, "read_only": True, "task": data["task"], "version": data["version"],
            "jobs": anchor["jobs"], "source": anchor.get("external"), "budget": data["budget"]}


def _cost(execution: dict[str, Any]) -> int:
    if execution["kind"] != "hyperopt":
        return 0
    epochs = execution["options"].get("epochs")
    if type(epochs) is not int or not 1 <= epochs < 2**31:
        raise ValidationError("A Hyperopt job needs a positive frozen epoch count.")
    return epochs


def _archive_inputs(root: Path, spec: dict[str, Any]) -> dict[str, bytes]:
    return {f"inputs/{name}": data for name, data in _frozen_files(root, spec).items()}


def start_loop(store: Store, settings: WorkerSettings, raw: bytes) -> dict[str, Any]:
    data = _input(raw)
    recipe = _recipe(settings)
    assert settings.continuation is not None
    start_sha = digest(encode_json([data, settings.profile, recipe]))
    existing = store.loop_get(data["task"])
    if existing is not None:
        if existing["start_sha256"] != start_sha:
            raise ValidationError("This task already has a loop with a different frozen authorization.")
        return loop_status(store, data["task"])
    anchor = _anchor(store.project.root, data, store)
    external = anchor.pop("external", None)
    identity = ["fse", data["task"]] if external is None else [external["provider"], external["task_id"]]
    spent = dict.fromkeys(BUDGET, 0)
    bindings: list[tuple[str, str, Mapping[str, bytes] | None]] = []
    for ref in anchor["jobs"]:
        job = _job(store, ref, data["task"], data["version"])
        files = None
        if job["state"] == "prepared":
            spent["jobs"] += 1
            spent["hyperopt_epochs"] += _cost(job["spec"]["execution"])
            files = _archive_inputs(store.project.root, job["spec"])
        bindings.append((job["job_id"], job["input_sha256"], files))
    if any(spent[key] > data["budget"][key] for key in BUDGET):
        raise ValidationError("The prepared starting jobs exceed the authorized budget.")
    store.loop_register({
        **anchor, "task": data["task"], "profile": settings.profile, "state": "active",
        "anchor_sha256": digest(encode_json(identity)), "start_sha256": start_sha,
        "recipe_sha256": recipe, "require_analysis": settings.continuation["require_analysis"],
        "budget": data["budget"], "spent": spent,
        "source": external, "step": 0, "pending": None, "decision": None, "claim": None,
        "request": None, "pause_reason": None, "grants": [],
    }, bindings)
    return loop_status(store, data["task"])


def _recipe(settings: WorkerSettings) -> str:
    if settings.continuation is None:
        raise ValidationError("Configure the project continuation command in .fse/worker.json.")
    return digest(encode_json({"continuation": settings.continuation, "analysis": settings.analysis,
                               "executable": settings.executable, "runner": settings.runner,
                               "runner_reconciles": settings.runner_reconciles}))


def _fault_code(record: dict[str, Any]) -> str | None:
    if record["state"] != "paused" or record.get("pause_origin") != "fault":
        return None
    if "fault_code" in record:
        code = record["fault_code"]
        return code if isinstance(code, str) else "unknown"
    # Older stores persisted the diagnostic only. Do not infer a fault from arbitrary host text.
    for code in RECONCILABLE_FAILURES:
        if record.get("pause_reason") == f"Project continuation failed ({code}).":
            return code
    return "unknown"


def loop_status(store: Store, task: str) -> dict[str, Any]:
    record = store.loop_get(task)
    if record is None:
        raise ValidationError("No research loop is registered for this task.")
    jobs = []
    for ref in record["jobs"]:
        job = store.job(ref["job_id"])
        progress = store.job_progress(ref["job_id"]) if job["state"] == "claimed" else None
        jobs.append({**ref, "state": job["state"], **({"execution": progress} if progress is not None else {})})
    phase, next_action = record["state"], None
    if phase == "awaiting_event":
        next_action = "verify_successor_event"
    elif phase == "active":
        if record["pending"] is not None:
            phase, next_action = "decision_saved", "submit"
        elif any(job["state"] not in TERMINAL for job in jobs):
            phase, next_action = "awaiting_native", "reconcile_native"
            failed_phase = next((job["execution"] for job in jobs
                                 if job.get("execution", {}).get("status") in {"retry_wait", "blocked"}), None)
            if failed_phase is not None:
                phase = "blocked" if failed_phase["status"] == "blocked" else "waiting_recovery"
        elif record.get("awaiting_request_sha256") is not None:
            phase, next_action = "awaiting_response", "verify_response"
        elif record["claim"] and record["claim"]["expires"] > int(time.time()):
            phase, next_action = "deciding", "save_decision"
        else:
            phase, next_action = "awaiting_decision", "read_analysis_and_decide"
            for job in jobs:
                if record["require_analysis"] and job["state"] == "completed" and not store.result(job["job_id"])["analyses"]:
                    phase, next_action = "awaiting_analysis", "read_analysis_and_decide"
                    break
    public = ("task", "profile", "state", "source", "candidate", "hypothesis", "step", "spent", "budget",
              "anchor_sha256", "revision", "decision", "pending", "pause_reason")
    original_remaining = {key: record["budget"][key] - record["spent"][key] for key in BUDGET}
    origin = record.get("pause_origin", "legacy") if record["state"] == "paused" else None
    kind = {"operator": "user_paused", "planner": "awaiting_project", "fault": "requires_reconciliation",
            "recorded": "recorded_pause", "legacy": "unknown_pause"}.get(origin) if origin is not None else None
    if record["state"] == "budget_exhausted":
        kind = "budget_exhausted"
    condition = {"user_paused": "operator_resume", "awaiting_project": "verify_project_checkpoint",
                 "requires_reconciliation": "verify_original_receipt", "unknown_pause": "verify_original_pause",
                 "budget_exhausted": "verify_authorization",
                 "recorded_pause": "verify_authorization"}.get(kind) if kind is not None else None
    return {**{key: record[key] for key in public}, "jobs": jobs, "phase": phase, "next_action": next_action,
            "pause_origin": origin, "pause_kind": kind, "resume_condition": condition,
            "fault_code": _fault_code(record),
            "awaiting_request_sha256": record.get("awaiting_request_sha256"),
            **({"retired_request_sha256": record["retired_callback"]["request"]["request_sha256"]}
               if record.get("retired_callback") else {}),
            "fault_request_sha256": (record.get("request") or {}).get("request_sha256") if origin == "fault" else None,
            "reserved_hyperopt_epochs": record["spent"]["hyperopt_epochs"] +
                sum(item.get("spent", 0) for item in record.get("grants", [])),
            "budget_remaining": original_remaining, "authorized_budget_remaining": _remaining(record),
            "grants": record.get("grants", []), "granted_budget_remaining": granted_remaining(record)}


def set_pause(store: Store, task: str, settings: WorkerSettings | None, reason: str | None, *,
              expected_revision: int | None = None, expected_request_sha256: str | None = None,
              expected_recorded_response_sha256: str | None = None) -> dict[str, Any]:
    recorded = expected_recorded_response_sha256 is not None
    guarded = recorded or expected_revision is not None or expected_request_sha256 is not None
    if guarded and (settings is None or type(expected_revision) is not int or expected_revision < 0
                    or not isinstance(expected_request_sha256, str) or not DIGEST.fullmatch(expected_request_sha256)):
        raise ValidationError("Conditional recovery requires the exact revision and request SHA-256.")
    while True:
        record = store.loop_get(task)
        if record is None:
            raise ValidationError("No research loop is registered for this task.")
        decision = record.get("decision") or {}
        if guarded and (record["state"] != "paused" or record["revision"] != expected_revision
                        or record.get("pause_origin") != ("recorded" if recorded else "planner")
                        or record.get("pending") is not None or decision.get("action") != "pause"
                        or decision.get("request_sha256") != expected_request_sha256):
            raise ValidationError("The saved checkpoint changed. Inspect the current pause before recovery.")
        if settings is not None:
            if record.get("pause_origin") == "recorded":
                if (not isinstance(expected_recorded_response_sha256, str)
                        or not DIGEST.fullmatch(expected_recorded_response_sha256)
                        or decision.get("recorded_response_sha256") != expected_recorded_response_sha256
                        or decision.get("reason") != record.get("pause_reason")
                        or any(record.get(key) is not None for key in ("claim", "request", "awaiting_request_sha256"))):
                    raise ValidationError("A recorded pause requires the exact stored response and a settled checkpoint.")
                history = store.loop_history(task)
                if not history or history[-1] != {"step": record["step"] - 1, "decision": decision}:
                    raise ValidationError("The recorded pause does not match the last saved decision.")
            if record["state"] not in {"paused", "active"}:
                raise ValidationError("Only an active or paused research loop can be resumed.")
            if _fault_code(record) in RECONCILABLE_FAILURES:
                raise ValidationError("Verify the original reply and use loop reconcile for this callback.")
            if settings.profile != record["profile"] or _recipe(settings) != record["recipe_sha256"]:
                raise ValidationError("Restore the originally authorized worker settings before resuming.")
            _evidence_identity(store, record)
            if record["state"] == "active":
                break
            target = "awaiting_event" if record.get("retired_callback") else "active"
            updates = {"state": target, "pause_reason": None, "pause_origin": None, "claim": None,
                       "fault_code": None}
            if target == "awaiting_event":
                pin = record["retired_callback"]["request"]["request_sha256"]
                if (record.get("pause_origin") != "operator" or record.get("awaiting_request_sha256") != pin
                        or record.get("request") != {"sealed_request_sha256": pin}):
                    raise ValidationError("The operator pause no longer matches the sealed callback.")
                updates.update(request=None, awaiting_request_sha256=None)
        else:
            why = _text(reason or "user_paused", "pause reason")
            if record["state"] == "paused" and record.get("pause_origin") == "operator" and record["pause_reason"] == why:
                break
            if record["state"] not in {"active", "paused", "awaiting_event"}:
                raise ValidationError("Only an active or waiting research loop can be paused.")
            updates = {"state": "paused", "pause_reason": why, "pause_origin": "operator", "claim": None}
            if record.get("retired_callback"):
                # Older readers resume a pause as active. Block their tick and their reconciliation.
                pin = record["retired_callback"]["request"]["request_sha256"]
                updates.update(request={"sealed_request_sha256": pin}, awaiting_request_sha256=pin)
            elif record.get("request") and (record.get("claim") or _fault_code(record) in RECONCILABLE_FAILURES):
                # An operator pause can supersede an in-flight delivery or its fault, never its identity.
                updates["awaiting_request_sha256"] = record["request"]["request_sha256"]
        if store.loop_update(task, record["revision"], {**record, **updates}) is not None:
            break
        if guarded:
            raise ValidationError("The saved checkpoint changed during recovery.")
    return loop_status(store, task)


def _evidence_identity(store: Store, record: dict[str, Any]) -> None:
    if record["source"] is not None:
        verify_external(store.project.root, record["source"])
    for ref in record["jobs"]:
        job = _job(store, ref, record["task"], record["candidate"]["version"])
        if job["state"] in TERMINAL:
            _analysis(store, job["job_id"], _verified_result(store, job), ref)


def _callback_evidence_ready(record: dict[str, Any], request: dict[str, Any]) -> bool:
    """A callback can report a verified failure without repeating the original job."""
    evidence = request.get("evidence")
    if not isinstance(evidence, list) or not evidence:
        return False
    if not record["jobs"]:
        return record.get("source") is not None
    return len(evidence) == len(record["jobs"]) and all(
        isinstance(item, dict) and isinstance(item.get("state"), str) and item["state"] in TERMINAL
        for item in evidence
    )


def reconcile_fault(store: Store, task: str, settings: WorkerSettings, *,
                    expected_revision: int, expected_request_sha256: str,
                    record_pause: bytes | None = None, expected_response_sha256: str | None = None) -> dict[str, Any]:
    """Reopen a verified callback, or record its original pause without reopening it."""
    record = store.loop_get(task)
    request = (record or {}).get("request")
    if (not record or type(expected_revision) is not int or record["revision"] != expected_revision
            or not isinstance(expected_request_sha256, str) or not DIGEST.fullmatch(expected_request_sha256)
            or record["task"] != task or record.get("pending") is not None or record.get("claim") is not None
            or not isinstance(request, dict) or request.get("request_sha256") != expected_request_sha256
            or settings.profile != record["profile"] or _recipe(settings) != record["recipe_sha256"]
            or not _callback_evidence_ready(record, request)):
        raise ValidationError("No matching failed continuation checkpoint.")
    waiting = (record["state"] == "active" and record.get("pause_origin") is None
               and record.get("awaiting_request_sha256") == expected_request_sha256)
    failed = _fault_code(record) in RECONCILABLE_FAILURES and record.get("awaiting_request_sha256") is None
    if not (waiting or failed):
        raise ValidationError("No matching failed continuation checkpoint.")
    if record_pause is not None or expected_response_sha256 is not None:
        if (not failed or not isinstance(record_pause, bytes) or not 0 < len(record_pause) <= MAX_SPEC_BYTES
                or not isinstance(expected_response_sha256, str)
                or hashlib.sha256(record_pause).hexdigest() != expected_response_sha256):
            raise ValidationError("Recording a pause requires a fault and the exact verified response bytes.")
        response = _decision(record_pause, request)
        if response["action"] != "pause":
            raise ValidationError("Only an original pause can be recorded without reopening the callback.")
        _verify_saved_request(store, record, settings, expired_pause=True)
        _save_decision(store, record, request, response, recorded_response_sha256=expected_response_sha256)
        return loop_status(store, task)
    _verify_saved_request(store, record, settings)
    updated = {**record, "state": "active", "pause_reason": None, "pause_origin": None}
    updated.pop("fault_code", None)
    updated.pop("awaiting_request_sha256", None)
    if store.loop_update(task, expected_revision, updated) is None:
        raise ValidationError("The saved checkpoint changed during recovery.")
    return loop_status(store, task)


def handoff_undelivered(store: Store, task: str, settings: WorkerSettings, *, stage: str,
                        expected_revision: int, expected_request_sha256: str,
                        guard: Callable[[str, int, bytes], AbstractContextManager[dict[str, Any]]]) -> dict[str, Any]:
    """Host-only handoff. The trusted transport guard holds its exclusion through the write.

    It must authenticate the original no-send record, fence its sender, reject any
    attempt, reply or conflict, and verify current authority. Activation additionally
    requires an independent eligible event and a compatible receiver. No CLI flags
    or callback responses can provide these checks.
    """
    row = store.loop_get(task)
    if (stage not in ("seal", "activate") or not row or row["task"] != task
            or type(expected_revision) is not int or expected_revision < 0 or row["revision"] != expected_revision
            or not isinstance(expected_request_sha256, str) or not DIGEST.fullmatch(expected_request_sha256)
            or settings.profile != row["profile"] or _recipe(settings) != row["recipe_sha256"]
            or any(row.get(k) is not None for k in ("claim", "pending", "pause_origin", "pause_reason", "fault_code"))):
        raise ValidationError("No matching undelivered callback checkpoint.")
    retired = row.get("retired_callback")
    activating = stage == "activate"
    if activating:
        if (row["state"] != "awaiting_event" or not isinstance(retired, dict)
                or row.get("request") is not None or row.get("awaiting_request_sha256") is not None):
            raise ValidationError("No sealed callback is waiting for an event.")
        request = retired.get("request")
    else:
        if (row["state"] != "active" or retired is not None
                or row.get("awaiting_request_sha256") != expected_request_sha256):
            raise ValidationError("Only a deferred callback can be sealed.")
        request = row.get("request")
    if (not isinstance(request, dict) or request.get("request_sha256") != expected_request_sha256
            or not _callback_evidence_ready(row, request)):
        raise ValidationError("The undelivered request or terminal receipts changed.")
    raw = encode_json(request).encode("ascii")
    body = {k: v for k, v in request.items() if k != "request_sha256"}
    if len(raw) > MAX_REQUEST_BYTES or digest(encode_json(body)) != expected_request_sha256:
        raise ValidationError("The saved callback bytes do not match the original digest.")
    committed = False
    with guard(stage, expected_revision, raw) as receipt:
        expected = {"stage": stage, "project_id": store.project_id, "task": task, "step": row["step"],
                    "revision": expected_revision, "request_sha256": expected_request_sha256,
                    "status": "verified_no_send"}
        pins = ("proof_sha256", "authorization_sha256") + (("event_sha256",) if activating else ())
        exact_object(receipt, *expected, *pins)
        if (any(type(receipt[k]) is not type(v) or receipt[k] != v for k, v in expected.items())
                or any(not isinstance(receipt[k], str) or not DIGEST.fullmatch(receipt[k]) for k in pins)):
            raise ValidationError("Transport evidence does not match the exact checkpoint.")
        _verify_saved_request(store, {**row, "request": request}, settings)
        proof = {k: receipt[k] for k in ("proof_sha256", "authorization_sha256")}
        history = row.get("callback_handoffs", [])
        identities = {expected_request_sha256, hashlib.sha256(raw).hexdigest(), proof["authorization_sha256"]}
        for item in history:
            identities.update((item["event_sha256"], item["proof_sha256"], item["request"]["request_sha256"]))
        if proof["proof_sha256"] in identities:
            raise ValidationError("The no-send proof must identify this delivery alone.")
        if retired is None:
            sealed = {"request": request, "revision": expected_revision, **proof}
            updated = {**row, "state": "awaiting_event", "retired_callback": sealed, "request": None}
            del updated["awaiting_request_sha256"]
        else:
            event = receipt["event_sha256"]
            if (any(retired.get(k) != v for k, v in proof.items())
                    or event == proof["proof_sha256"] or event in identities):
                raise ValidationError("Missing independent event or changed transport proof.")
            entry = {**retired, "event_sha256": event, "activation_revision": expected_revision}
            updated = {**row, "state": "active", "callback_handoffs": [*history, entry]}
            del updated["retired_callback"]
            successor = _bind_request(body, updated)
            if len(encode_json(successor)) > MAX_REQUEST_BYTES:
                raise ValidationError("Cannot prepare a bounded successor request.")
            updated["request"] = successor
        if store.loop_update(task, expected_revision, updated) is None:
            raise ValidationError("The saved checkpoint changed during handoff.")
        committed = True
    if not committed:
        raise ValidationError("The guard suppressed a handoff failure. Inspect the checkpoint.")
    return loop_status(store, task)


def _expired_request_matches(record: dict[str, Any], current: dict[str, Any]) -> bool:
    """Only whole groups of grants expiring together can explain a smaller balance."""
    saved = record["request"]
    budget = saved.get("budget_remaining")
    now = int(time.time())
    if not isinstance(budget, dict) or current["budget_remaining"] != _remaining(record, now=now):
        return False
    original = budget.get("hyperopt_epochs")
    remaining = current["budget_remaining"]["hyperopt_epochs"]
    if type(original) is not int or original <= remaining:
        return False
    expired: dict[int, int] = {}
    for grant in record.get("grants", []):
        terms = {k: v for k, v in grant.items() if k not in ("spent", "grant_sha256")}
        spent = grant.get("spent", 0)
        if (digest(encode_json(terms)) != grant.get("grant_sha256") or type(spent) is not int
                or not 0 <= spent <= grant["hyperopt_epochs"]):
            return False
        expiry = grant["expires_at"]
        if expiry <= now:
            expired[expiry] = expired.get(expiry, 0) + grant["hyperopt_epochs"] - spent
    for expiry in sorted(expired, reverse=True):
        remaining += expired[expiry]
        if remaining == original:
            payload = {k: v for k, v in current.items() if k != "request_sha256"}
            payload["budget_remaining"] = {**current["budget_remaining"], "hyperopt_epochs": original}
            return encode_json({**payload, "request_sha256": digest(encode_json(payload))}) == encode_json(saved)
    return False


def _verify_saved_request(store: Store, record: dict[str, Any], settings: WorkerSettings, *,
                          expired_pause: bool = False) -> None:
    if record["source"] is not None and record["jobs"]:
        verify_external(store.project.root, record["source"])
    current = _request(store, record, settings, verify_only=True)
    matches = (current is not None and _expired_request_matches(record, current)
               if expired_pause else current == record["request"])
    if not matches:
        raise ValidationError("The original continuation evidence or authorization has changed.")


def _request(store: Store, record: dict[str, Any], settings: WorkerSettings, *,
             verify_only: bool = False) -> dict[str, Any] | None:
    from .worker import _analyze

    evidence: list[dict[str, Any]] = []
    status = None
    if record["source"] is not None and not record["jobs"]:
        external = verify_external(store.project.root, record["source"])
        evidence = external["evidence"]
        status = external["verdict"]
    for ref in record["jobs"]:
        job = _job(store, ref, record["task"], record["candidate"]["version"])
        if job["state"] not in TERMINAL:
            return None
        result = _verified_result(store, job)
        analysis = _analysis(store, job["job_id"], result, ref)
        if job["state"] == "completed" and analysis is None:
            if settings.analysis is not None and not verify_only:
                attempt = _analyze(store, settings.profile, job["job_id"], settings.analysis, retry_interrupted=True)
                if attempt["analysis_state"] == "claimed" or attempt.get("analysis_failure") == "worker_interrupted":
                    return None
                analysis = _analysis(store, job["job_id"], store.result(job["job_id"]), ref)
            if analysis is None and record["require_analysis"]:
                raise ValidationError("The loop requires a verified analysis. Attach it and resume.")
        evidence.append({
            **ref, "state": job["state"], "spec": job["spec"], "result_sha256": result["result_sha256"],
            "native": result["native"], "analysis": analysis, "artifacts": store.archive(job["job_id"]),
        })
    payload = {
        "schema_version": 1, "task": record["task"], "step": record["step"],
        "project_id": store.project_id, "anchor_sha256": record["anchor_sha256"],
        "contract": record["contract"], "candidate": record["candidate"], "hypothesis": record["hypothesis"],
        "budget_remaining": _remaining(record), "evidence": evidence, "prior_jobs": record["prior_jobs"],
        "previous_decision": record["decision"], "historical_verdict": status, "historical_source": record["source"],
    }
    return _bind_request(payload, record)


def _bind_request(payload: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    history = record.get("callback_handoffs")
    if history and history[-1]["request"]["step"] == record["step"]:
        last = history[-1]
        payload["callback_origin"] = {"request_sha256": last["request"]["request_sha256"],
                                      "proof_sha256": last["proof_sha256"], "event_sha256": last["event_sha256"]}
    return {**payload, "request_sha256": digest(encode_json(payload))}


def _decision(raw: bytes, request: dict[str, Any]) -> dict[str, Any]:
    response = parse_json(raw)
    action = response.get("action") if isinstance(response, dict) else None
    if action not in ("controls", "next", "complete", "pause", "defer"):
        raise ValidationError("The project handler must choose controls, next, complete, pause or defer.")
    exact_object(response, "schema_version", "request_sha256", "verdict", "action", "reason",
                 *(("jobs",) if action in ("controls", "next") else ()),
                 *(("candidate", "hypothesis") if action == "next" else ()))
    if (type(response["schema_version"]) is not int or response["schema_version"] != 1
            or response["request_sha256"] != request["request_sha256"]):
        raise ValidationError("The continuation decision belongs to a different request.")
    for key in ("reason", "verdict"):
        _text(response[key], key)
    if action == "defer" and response["verdict"] != "awaiting_response":
        raise ValidationError("A deferred callback requires the awaiting_response verdict.")
    return response


def _save_decision(store: Store, record: dict[str, Any], request: dict[str, Any], response: dict[str, Any], *,
                   recorded_response_sha256: str | None = None) -> None:
    action = response["action"]
    if action == "defer":
        if not _callback_evidence_ready(record, request):
            raise ValidationError("A deferred response requires verified external evidence or terminal job receipts.")
        # Release the lease without recording a decision or changing the immutable request.
        store.loop_update(record["task"], record["revision"], {
            **record, "claim": None, "awaiting_request_sha256": request["request_sha256"],
        })
        return
    decision = {key: response[key] for key in ("request_sha256", "verdict", "action", "reason")}
    decision["evidence"] = [
        {key: ref[key] for key in ("job_id", "input_sha256", "result_sha256", "result", "receipt") if key in ref}
        | ({"analysis": ref["analysis"].get("analysis_id", ref.get("analysis_ref"))} if ref.get("analysis") else {})
        for ref in request["evidence"]
    ]
    if request["historical_verdict"] is not None:
        decision["historical_verdict"] = request["historical_verdict"]
    updated = {**record, "claim": None, "request": None, "decision": decision}
    staged: list[tuple[Spec, Mapping[str, bytes]]] = []
    if action == "complete":
        updated.update(state="completed")
    elif action == "pause":
        updated.update(state="paused", pause_origin="planner", pause_reason=response["reason"], step=record["step"] + 1)
        if recorded_response_sha256 is not None:
            updated.pop("fault_code", None)
            updated["pause_origin"] = "recorded"
            decision["recorded_response_sha256"] = recorded_response_sha256
    else:
        jobs = response["jobs"]
        if not isinstance(jobs, list) or not 1 <= len(jobs) <= 1000:
            raise ValidationError("Work decisions need a nonempty list of native job specifications.")
        for item in jobs:
            exact_object(item, "execution", "inputs",
                         *(("parameters",) if isinstance(item, dict) and "parameters" in item else ()))
            exact_object(item["execution"], "kind", "engine", "options")
            if not isinstance(item["execution"]["options"], dict):
                raise ValidationError("Native execution options must be an object.")
        candidate, hypothesis = record["candidate"], record["hypothesis"]
        if action == "next":
            candidate = validate_candidate(response["candidate"])
            hypothesis = _text(response["hypothesis"], "hypothesis")
            if candidate["version"] in record["versions"] or hypothesis.strip() == record["hypothesis"].strip():
                raise ValidationError("A next candidate requires a new version and hypothesis.")
        cost = {"jobs": len(jobs), "new_candidates": int(action == "next"),
                "hyperopt_epochs": sum(_cost(item["execution"]) for item in jobs)}
        remaining = _remaining(record)
        fits_iterations = record["next_iteration"] + len(jobs) - 1 <= record["contract"]["loop"]["max_iterations"]
        if not fits_iterations or any(cost[key] > remaining[key] for key in BUDGET):
            updated.update(state="budget_exhausted", pause_reason="requested_work_exceeds_remaining_budget")
            decision["requested_budget"] = cost
        else:
            refs = []
            identities = set()
            for index, item in enumerate(jobs, start=record["next_iteration"]):
                job_candidate = {**candidate, "parameters": item.get("parameters", candidate["parameters"])}
                snapshot = {**record["contract"], "execution": item["execution"], "inputs": item["inputs"],
                            "iteration": index, "candidate": job_candidate, "hypothesis": hypothesis}
                spec = Spec.freeze(encode_json(snapshot).encode("ascii"), store.project.root)
                frozen = parse_json(spec.snapshot)
                identity = digest(encode_json([frozen["candidate"], frozen["execution"], frozen["inputs"]]))
                if identity in identities:
                    raise ValidationError("The decision repeats a native job within one wave.")
                identities.add(identity)
                staged.append((spec, _archive_inputs(store.project.root, frozen)))
                refs.append(store.job_identity(spec))
            decision.update(candidate=candidate, hypothesis=hypothesis, jobs=refs, cost=cost)
            updated["pending"] = {"jobs": refs, "cost": cost, "candidate": candidate, "hypothesis": hypothesis}
    saved = store.loop_update(record["task"], record["revision"], updated,
                              decision=(record["step"], decision), stage=staged)
    if saved is None and recorded_response_sha256 is not None:
        raise ValidationError("The saved checkpoint changed during recovery.")


def _admit(store: Store, record: dict[str, Any]) -> None:
    pending = record["pending"]
    jobs = pending["jobs"]
    grant_cost = max(0, pending["cost"]["hyperopt_epochs"]
                    - max(0, record["budget"]["hyperopt_epochs"] - record["spent"]["hyperopt_epochs"]))
    grants = allocate_granted(record, grant_cost)
    base_epoch_cost = pending["cost"]["hyperopt_epochs"] - grant_cost
    spent = {key: record["spent"][key] + pending["cost"][key] for key in BUDGET}
    spent["hyperopt_epochs"] = record["spent"]["hyperopt_epochs"] + base_epoch_cost
    earlier = record["jobs"] or (record["source"]["jobs"] if record["source"] is not None else [])
    store.loop_update(record["task"], record["revision"], {
        **record, "pending": None, "jobs": jobs, "step": record["step"] + 1,
        "next_iteration": jobs[-1]["iteration"] + 1, "candidate": pending["candidate"],
        "hypothesis": pending["hypothesis"], "prior_jobs": [*record["prior_jobs"], *earlier],
        "versions": list(dict.fromkeys([*record["versions"], pending["candidate"]["version"]])),
        "spent": spent, "grants": grants,
    }, admit=[job["job_id"] for job in jobs])


def _tick(store: Store, record: dict[str, Any], settings: WorkerSettings) -> None:
    if record.get("retired_callback") is not None or record.get("awaiting_request_sha256") is not None:
        return
    if _recipe(settings) != record["recipe_sha256"]:
        raise ValidationError("Restore the originally authorized continuation and worker settings.")
    if record["pending"] is not None:
        _admit(store, record)
        return
    assert settings.continuation is not None
    now = int(time.time())
    if record["claim"] and record["claim"]["expires"] > now:
        return
    request = record["request"]
    if request is None:
        request = _request(store, record, settings)
    else:
        # Files and grants may change after reconciliation, even when the database revision has not.
        _verify_saved_request(store, record, settings)
    if request is None:
        return
    payload = encode_json(request).encode("ascii")
    if len(payload) > MAX_REQUEST_BYTES:
        raise ValidationError("Continuation request exceeds 512 KiB. Limit the jobs or evidence per wave.")
    deadline = settings.continuation["timeout_seconds"]
    claimed = store.loop_update(record["task"], record["revision"], {
        **record, "claim": {"id": str(uuid4()), "expires": now + deadline + 30}, "request": request,
    })
    if claimed is None:
        return
    fault_code = "workspace_unavailable"
    try:
        with tempfile.TemporaryDirectory(prefix="fse-decision-") as directory:
            work = Path(directory)
            (work / "request.json").write_bytes(payload)
            raw, failure = _command(work, settings.continuation["argv"], deadline, cwd=store.project.root)
        if raw is None:
            fault_code = failure or "command_unavailable"
            raise ValidationError(f"Project continuation failed ({failure}).")
        fault_code = "invalid_response"
        _save_decision(store, claimed, request, _decision(raw, request))
    except KeyboardInterrupt:
        store.loop_update(claimed["task"], claimed["revision"], {**claimed, "claim": None})
        raise
    except (ValidationError, OSError) as exc:
        reason = str(exc) if isinstance(exc, ValidationError) else "Continuation workspace unavailable."
        store.loop_update(claimed["task"], claimed["revision"],
                          {**claimed, "state": "paused", "pause_origin": "fault", "pause_reason": reason,
                           "fault_code": fault_code, "claim": None})


def advance_loops(store: Store, settings: WorkerSettings) -> list[dict[str, Any]]:
    advanced = []
    for record in store.loop_active(settings.profile):
        try:
            _tick(store, record, settings)
        except ValidationError as exc:
            store.loop_update(record["task"], record["revision"],
                              {**record, "state": "paused", "pause_origin": "fault", "pause_reason": str(exc),
                               "fault_code": "verification_failed", "claim": None})
        status = loop_status(store, record["task"])
        if status["revision"] != record["revision"]:
            advanced.append(status)
    return advanced


def reconcile_local_claim(store: Store, settings: WorkerSettings) -> dict[str, Any] | None:
    for record in store.loop_active(settings.profile):
        for ref in record["jobs"]:
            job_id = ref["job_id"]
            if store.job(job_id)["state"] == "claimed" and store.queued_profile(job_id) is None:
                try:
                    return run_backtest(store, job_id, settings.executable)
                except ValidationError as exc:
                    pause_native_error(store, settings.profile, job_id, exc)
                    return None
    return None


def pause_native_error(store: Store, profile: str, job_id: str, error: ValidationError) -> bool:
    if "loop" not in store.health()["capabilities"]:
        return False
    for record in store.loop_active(profile):
        if any(ref["job_id"] == job_id for ref in record["jobs"]):
            if store.job(job_id)["state"] not in TERMINAL:
                store.loop_update(record["task"], record["revision"], {
                    **record, "state": "paused", "pause_origin": "fault", "pause_reason": str(error), "claim": None,
                    "fault_code": "native_error",
                })
            return True
    return False
