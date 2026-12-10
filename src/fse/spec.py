"""Immutable task and iteration specifications."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

MAX_SPEC_BYTES = 256 * 1024
IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")
DIGEST = re.compile(r"[a-f0-9]{64}")
CONTRACT_FIELDS = (
    "schema_version", "task", "goal", "baseline", "scope", "constraints", "gates", "loop"
)
SPEC_FIELDS = (*CONTRACT_FIELDS, "iteration", "hypothesis", "candidate", "execution", "inputs")
OPERATORS = {"<", "<=", "==", ">=", ">"}


class ValidationError(ValueError):
    """Input fails the public FSE contract."""


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError("Duplicate JSON field")
        result[key] = value
    return result


def _invalid_number(_: str) -> None:
    raise ValidationError("JSON numbers must be finite")


def parse_json(raw: str | bytes) -> Any:
    try:
        return json.loads(
            raw, parse_float=Decimal, parse_constant=_invalid_number, object_pairs_hook=_object
        )
    except ValidationError:
        raise
    except (ValueError, ArithmeticError, RecursionError):
        raise ValidationError("Invalid JSON document") from None


def encode_json(value: Any) -> str:
    if isinstance(value, dict):
        fields = (f"{encode_json(key)}:{encode_json(value[key])}" for key in sorted(value))
        return "{" + ",".join(fields) + "}"
    if isinstance(value, list):
        return "[" + ",".join(encode_json(item) for item in value) + "]"
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValidationError("JSON numbers must be finite")
        return str(value)
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":"))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def exact_object(value: Any, *keys: str) -> dict[str, Any]:
    if not isinstance(value, dict) or value.keys() != set(keys):
        raise ValidationError("Expected fields " + ", ".join(keys))
    return value


def identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValidationError(f"{field} must use 1–63 lowercase letters, digits, hyphens or underscores")
    return value


def _text(value: Any, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field} must be a nonempty string")


def _string_list(value: Any, field: str) -> None:
    if not isinstance(value, list) or not value:
        raise ValidationError(f"{field} must be a nonempty list")
    for item in value:
        _text(item, field)


def _hash(value: Any, field: str) -> None:
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValidationError(f"{field} must be a lowercase SHA-256 digest")


def _gates(gates: Any) -> None:
    if not isinstance(gates, list) or not gates:
        raise ValidationError("gates must be a nonempty list")
    seen: set[tuple[str, str, str]] = set()
    for gate in gates:
        exact_object(gate, "metric", "source", "unit", "op", "threshold")
        for field in ("metric", "source", "unit", "op"):
            _text(gate[field], f"gate.{field}")
        if gate["op"] not in OPERATORS or type(gate["threshold"]) not in (int, Decimal):
            raise ValidationError("A gate needs a supported operator and numeric threshold")
        key = (gate["metric"], gate["source"], gate["op"])
        if key in seen:
            raise ValidationError("Duplicate gate for the same metric, source and operator")
        seen.add(key)


def validate_contract(data: Any) -> dict[str, Any]:
    data = exact_object(data, *CONTRACT_FIELDS)
    if type(data["schema_version"]) is not int or data["schema_version"] != 1:
        raise ValidationError("Unsupported task schema_version")
    identifier(data["task"], "task")
    _text(data["goal"], "goal")
    baseline = exact_object(data["baseline"], "version", "sha256")
    _text(baseline["version"], "baseline.version")
    _hash(baseline["sha256"], "baseline.sha256")
    scope = exact_object(data["scope"], "include", "exclude")
    for field in scope:
        _string_list(scope[field], f"scope.{field}")
    if not isinstance(data["constraints"], dict):
        raise ValidationError("constraints must be an object")
    if "release" in data["constraints"]:
        from .release import release_policy

        release_policy(data["constraints"]["release"])
    _gates(data["gates"])
    limit = exact_object(data["loop"], "max_iterations")["max_iterations"]
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValidationError("loop.max_iterations must be an integer from 1 to 1000")
    return data


def validate_candidate(data: Any) -> dict[str, Any]:
    candidate = exact_object(data, "version", "entrypoint", "parameters")
    _text(candidate["version"], "candidate.version")
    _text(candidate["entrypoint"], "candidate.entrypoint")
    if not isinstance(candidate["parameters"], dict):
        raise ValidationError("candidate.parameters must be an object")
    return candidate


def _freeze_inputs(root: Path, inputs: Any) -> list[dict[str, str]]:
    if not isinstance(inputs, list) or not inputs:
        raise ValidationError("inputs must identify at least one project file")
    frozen = []
    seen: set[Path] = set()
    for item in inputs:
        if not isinstance(item, dict) or item.keys() not in ({"role", "path"}, {"role", "path", "sha256"}):
            raise ValidationError("Each input needs a role, a project-relative path and optionally sha256")
        identifier(item["role"], "input.role")
        path = item["path"]
        if (
            not isinstance(path, str) or ":" in path or chr(92) in path
            or any(part in {"", ".", ".."} for part in path.split("/"))
        ):
            raise ValidationError("Input paths must use project-relative slash-separated file names")
        try:
            resolved = (root / path).resolve(strict=True)
            if not resolved.is_relative_to(root) or not resolved.is_file() or resolved in seen:
                raise ValidationError("Each input must identify a distinct file inside the project")
            if path.split("/", 1)[0].casefold() in {".fse", ".git"} or resolved.relative_to(root).parts[0].casefold() in {
                ".fse", ".git",
            }:
                raise ValidationError("Project state and Git metadata cannot be frozen as inputs")
            with resolved.open("rb") as stream:
                actual = hashlib.file_digest(stream, "sha256").hexdigest()
        except ValidationError:
            raise
        except (OSError, RuntimeError, ValueError):
            raise ValidationError("Cannot read a declared project input") from None
        if "sha256" in item:
            _hash(item["sha256"], "input.sha256")
            if item["sha256"] != actual:
                raise ValidationError("Declared input SHA-256 does not match the project file")
        seen.add(resolved)
        frozen.append({**item, "sha256": actual})
    if not any(item["role"] == "strategy" for item in frozen):
        raise ValidationError("At least one input must have the strategy role")
    return sorted(frozen, key=lambda item: (item["role"], item["path"]))


@dataclass(frozen=True)
class Spec:
    task: str
    iteration: int
    goal: str
    contract: str
    snapshot: str

    @classmethod
    def freeze(cls, raw: bytes, root: Path) -> Spec:
        if len(raw) > MAX_SPEC_BYTES:
            raise ValidationError("Task specification exceeds 256 KiB")
        data = exact_object(parse_json(raw), *SPEC_FIELDS)
        contract = validate_contract({field: data[field] for field in CONTRACT_FIELDS})
        task = contract["task"]
        _text(data["hypothesis"], "hypothesis")
        limit = contract["loop"]["max_iterations"]
        iteration = data["iteration"]
        if type(iteration) is not int or not 1 <= iteration <= limit:
            raise ValidationError("iteration must be within the declared loop budget")
        validate_candidate(data["candidate"])
        execution = exact_object(data["execution"], "kind", "engine", "options")
        identifier(execution["kind"], "execution.kind")
        _text(execution["engine"], "execution.engine")
        if not isinstance(execution["options"], dict):
            raise ValidationError("execution.options must be an object")
        # Freeze only file identities here. An execution adapter must revalidate the bytes it stages.
        data["inputs"] = _freeze_inputs(root, data["inputs"])
        return cls(task, iteration, data["goal"],
                   encode_json({key: data[key] for key in CONTRACT_FIELDS}), encode_json(data))
