"""Audited, expiring additions to an existing loop's Hyperopt epoch budget."""

from __future__ import annotations

import hashlib
import time
from typing import Any

from .loop_history import _reference
from .spec import ValidationError, digest, encode_json, exact_object, identifier, parse_json
from .store import StoreError

MAX_GRANT_EPOCHS = 2**31 - 1
MAX_GRANT_LIFETIME_SECONDS = 366 * 24 * 60 * 60
GRANT_FIELDS = ("schema_version", "task", "project_id", "anchor_sha256", "idempotency_key",
                "hyperopt_epochs", "expires_at", "evidence")


def _validated(raw: bytes, *, root, project_id: str, task: str, anchor: str,
               now: int) -> dict[str, Any]:
    if len(raw) > 256 * 1024:
        raise ValidationError("Hyperopt grant exceeds 256 KiB.")
    data = exact_object(parse_json(raw), *GRANT_FIELDS)
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValidationError("Unsupported Hyperopt grant schema_version.")
    if data["task"] != task or data["project_id"] != project_id or data["anchor_sha256"] != anchor:
        raise ValidationError("The grant does not match this project, task and original anchor.")
    identifier(data["idempotency_key"], "idempotency_key")
    amount, expires = data["hyperopt_epochs"], data["expires_at"]
    if type(amount) is not int or not 1 <= amount <= MAX_GRANT_EPOCHS:
        raise ValidationError("hyperopt_epochs must be a positive integer within the supported limit.")
    if type(expires) is not int or expires <= now or expires > now + MAX_GRANT_LIFETIME_SECONDS:
        raise ValidationError("expires_at must be a future Unix timestamp no more than 366 days away.")
    evidence, original = _reference(root, data["evidence"], "evidence")
    evidence_data = parse_json(original)
    statement = exact_object(evidence_data, *GRANT_FIELDS[:-1],
                             *(("justification",) if isinstance(evidence_data, dict)
                               and "justification" in evidence_data else ()))
    for key in GRANT_FIELDS[:-1]:
        if encode_json(statement[key]) != encode_json(data[key]):
            raise ValidationError(f"evidence.{key} does not match the grant authorization.")
    if "justification" in statement and (not isinstance(statement["justification"], str)
                                         or not statement["justification"].strip()
                                         or len(statement["justification"]) > 4000):
        raise ValidationError("evidence.justification must be nonempty text of at most 4000 characters.")
    return {
        "idempotency_key": data["idempotency_key"], "hyperopt_epochs": amount,
        "expires_at": expires, "evidence": evidence,
        "evidence_sha256": evidence["sha256"],
        "authorization_sha256": hashlib.sha256(raw).hexdigest(),
    }


def grant_hyperopt(store, task: str, raw: bytes, *, now: int | None = None,
                   resume: bool = False) -> dict[str, Any]:
    task = identifier(task, "task")
    record = store.loop_get(task)
    if record is None:
        raise ValidationError("No research loop is registered for this task.")
    current_time = int(time.time()) if now is None else now
    if record["state"] not in {"active", "paused", "budget_exhausted"}:
        raise ValidationError("Hyperopt grants require an active, paused or budget-exhausted loop.")
    grant = _validated(raw, root=store.project.root, project_id=store.project_id,
                       task=task, anchor=record["anchor_sha256"], now=current_time)
    grants = record.get("grants", [])
    for existing in grants:
        if existing["idempotency_key"] == grant["idempotency_key"]:
            if existing["authorization_sha256"] != grant["authorization_sha256"]:
                raise ValidationError("An idempotency_key is already bound to different authorization bytes.")
            return {"task": task, "project_id": store.project_id, "anchor_sha256": record["anchor_sha256"],
                    "grant": existing, "revision": record["revision"], "replayed": True}
        if existing.get("evidence_sha256") == grant["evidence_sha256"]:
            raise ValidationError("Authorization evidence is already bound to another idempotency_key.")
    if record.get("request") is not None or record.get("retired_callback") is not None:
        raise ValidationError("A continuation request is already persisted; let that callback settle before granting.")
    if record.get("claim") and record["claim"].get("expires", 0) > current_time:
        raise ValidationError("A continuation claim is in progress; retry the grant after it completes or expires.")
    if record["state"] == "budget_exhausted" and not resume:
        raise ValidationError("This loop is budget_exhausted; use --resume to explicitly resume if the saved request fits.")
    if record["state"] != "budget_exhausted" and resume:
        raise ValidationError("--resume applies only to a budget_exhausted loop.")
    if sum(item["hyperopt_epochs"] for item in grants) + grant["hyperopt_epochs"] > MAX_GRANT_EPOCHS:
        raise ValidationError("The total granted Hyperopt epochs exceed the supported limit.")
    updated_record = record
    if record["state"] == "budget_exhausted":
        requested = (record.get("decision") or {}).get("requested_budget")
        if isinstance(requested, dict):
            available = {key: record["budget"][key] - record["spent"][key] for key in
                         ("jobs", "hyperopt_epochs", "new_candidates")}
            available["hyperopt_epochs"] += granted_remaining(record, now=current_time) + grant["hyperopt_epochs"]
            iterations_fit = (record["next_iteration"] + requested.get("jobs", 0) - 1
                              <= record["contract"]["loop"]["max_iterations"])
            if iterations_fit and all(type(requested.get(key)) is int and requested[key] <= available[key]
                                      for key in available):
                grant["resume_budget_exhausted"] = True
                updated_record = {**record, "state": "active", "step": record["step"] + 1,
                                  "pause_reason": None}
            else:
                raise ValidationError("The saved request exceeds a non-Hyperopt limit or the iteration cap.")
        else:
            raise ValidationError("The exhausted loop has no saved budget request that can be resumed.")
    grant["grant_sha256"] = digest(encode_json(grant))
    updated = store.loop_add_grant(task, record["revision"], updated_record, grant)
    if updated is None:
        latest = store.loop_get(task)
        if latest is not None:
            for existing in latest.get("grants", []):
                if existing["idempotency_key"] == grant["idempotency_key"]:
                    if existing["authorization_sha256"] == grant["authorization_sha256"]:
                        return {"task": task, "project_id": store.project_id,
                                "anchor_sha256": latest["anchor_sha256"], "grant": existing,
                                "revision": latest["revision"], "replayed": True}
                    raise ValidationError("An idempotency_key is already bound to different authorization bytes.")
        raise StoreError("The loop changed concurrently; re-read status and retry this authorization file.")
    return {"task": task, "project_id": store.project_id, "anchor_sha256": updated["anchor_sha256"],
            "grant": grant, "revision": updated["revision"], "replayed": False}


def granted_remaining(record: dict[str, Any], *, now: int | None = None) -> int:
    current_time = int(time.time()) if now is None else now
    return sum(max(0, grant["hyperopt_epochs"] - grant.get("spent", 0))
               for grant in record.get("grants", []) if grant["expires_at"] > current_time)


def allocate_granted(record: dict[str, Any], epochs: int, *, now: int | None = None) -> list[dict[str, Any]]:
    current_time = int(time.time()) if now is None else now
    grants = [dict(item) for item in record.get("grants", [])]
    for grant in grants:
        if epochs <= 0:
            break
        if grant["expires_at"] <= current_time:
            continue
        available = grant["hyperopt_epochs"] - grant.get("spent", 0)
        used = min(epochs, max(0, available))
        grant["spent"] = grant.get("spent", 0) + used
        epochs -= used
    if epochs:
        raise ValidationError("The pending Hyperopt work exceeds currently valid granted epochs.")
    return grants
