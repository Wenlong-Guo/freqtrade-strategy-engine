"""Verify immutable, project-local references to external loop history."""

from __future__ import annotations

import hashlib
import hmac
import re
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from .spec import ValidationError, identifier, parse_json


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def _object(value: Any, name: str, keys: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise ValidationError(f"{name} must be an object with keys {sorted(keys)}")
    return value


def _nonempty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{name} must be a nonempty string")
    return value


def _hash(value: Any, name: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValidationError(f"{name} must be a lowercase SHA-256 digest")
    return value


def _reference(root: Path, reference: Any, name: str) -> tuple[dict[str, str], bytes]:
    reference = _object(reference, name, {"path", "sha256"})
    raw_path = _nonempty(reference["path"], f"{name}.path")
    expected = _hash(reference["sha256"], f"{name}.sha256")
    body = raw_path[2:] if raw_path.startswith("./") else raw_path
    relative = PurePosixPath(body)
    if ("\\" in raw_path or ":" in raw_path or PureWindowsPath(raw_path).drive
            or not relative.parts or relative.is_absolute()
            or relative.as_posix() != body
            or any(part in {"", ".", ".."} or part.casefold() == ".git" for part in relative.parts)):
        raise ValidationError(f"{name}.path is not a safe project-relative path")

    path = root.joinpath(*relative.parts)
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValidationError(f"{name}.path must not traverse symbolic links")
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, ValueError):
        raise ValidationError(f"{name}.path must resolve to a file inside the project root") from None
    try:
        metadata = resolved.stat()
        if not stat.S_ISREG(metadata.st_mode):
            raise ValidationError(f"{name}.path must reference a regular file")
        raw = resolved.read_bytes()
    except OSError as error:
        raise ValidationError(f"{name}.path cannot be read: {error}") from None
    actual = hashlib.sha256(raw).hexdigest()
    if not hmac.compare_digest(actual, expected):
        raise ValidationError(f"{name}.sha256 does not match the referenced file")
    return {"path": raw_path, "sha256": expected}, raw


def _json_object(raw: bytes, name: str) -> dict[str, Any]:
    try:
        value = parse_json(raw)
    except ValidationError as error:
        raise ValidationError(f"{name} is not valid JSON: {error}") from None
    if not isinstance(value, dict):
        raise ValidationError(f"{name} must contain a JSON object")
    return value


def _check_metadata(native: dict[str, Any], *, job_id: str, input_sha256: str,
                    version: str, name: str) -> None:
    for key, expected in (("job_id", job_id), ("input_sha256", input_sha256), ("version", version)):
        if key in native and native[key] != expected:
            raise ValidationError(f"{name}.{key} does not match the external history identity")


def verify_external(root: Path, source: Any) -> dict[str, Any]:
    """Verify the pinned external history bundle without contacting its provider.

    Every referenced file must be a regular, non-symlink file beneath ``root``.
    Plan and receipt references are verified as opaque bytes. Result, analysis,
    and verdict references also provide JSON metadata for identity checks.
    """
    try:
        root = Path(root).resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise ValidationError(f"root cannot be resolved: {error}") from None
    if not root.is_dir():
        raise ValidationError("root must be a project directory")
    source = _object(source, "source", {"provider", "task_id", "version", "plan", "jobs", "verdict"})
    identifier(source["provider"], "source.provider")
    _nonempty(source["task_id"], "source.task_id")
    version = _nonempty(source["version"], "source.version")
    _reference(root, source["plan"], "source.plan")

    jobs = source["jobs"]
    if not isinstance(jobs, list) or not jobs:
        raise ValidationError("source.jobs must be a nonempty list")
    evidence: list[dict[str, Any]] = []
    seen_job_ids: set[str] = set()
    for index, item in enumerate(jobs):
        name = f"source.jobs[{index}]"
        item = _object(item, name, {"job_id", "input_sha256", "receipt", "result", "analysis"})
        job_id = _nonempty(item["job_id"], f"{name}.job_id")
        if job_id in seen_job_ids:
            raise ValidationError(f"{name}.job_id is duplicated")
        seen_job_ids.add(job_id)
        input_sha256 = _hash(item["input_sha256"], f"{name}.input_sha256")
        receipt, _ = _reference(root, item["receipt"], f"{name}.receipt")
        result_ref, result_raw = _reference(root, item["result"], f"{name}.result")
        native = _json_object(result_raw, f"{name}.result")
        _check_metadata(native, job_id=job_id, input_sha256=input_sha256, version=version,
                        name=f"{name}.result")
        if "receipt_sha256" in native and native["receipt_sha256"] != receipt["sha256"]:
            raise ValidationError(f"{name}.result.receipt_sha256 does not match the raw receipt")
        analysis_ref = None
        analysis = None
        if item["analysis"] is not None:
            analysis_ref, analysis_raw = _reference(root, item["analysis"], f"{name}.analysis")
            analysis = _json_object(analysis_raw, f"{name}.analysis")
            _check_metadata(analysis, job_id=job_id, input_sha256=input_sha256, version=version,
                            name=f"{name}.analysis")
        evidence.append({
            "job_id": job_id,
            "input_sha256": input_sha256,
            "native": native,
            "analysis": analysis,
            "receipt": receipt,
            "result": result_ref,
            "analysis_ref": analysis_ref,
        })

    verdict = _object(source["verdict"], "source.verdict", {"status", "reference"})
    _nonempty(verdict["status"], "source.verdict.status")
    if verdict["reference"] is not None:
        _, verdict_raw = _reference(root, verdict["reference"], "source.verdict.reference")
        metadata = _json_object(verdict_raw, "source.verdict.reference")
        if "status" in metadata and metadata["status"] != verdict["status"]:
            raise ValidationError("source.verdict.status does not match the referenced verdict")
    return {"source": source, "evidence": evidence, "verdict": verdict}
