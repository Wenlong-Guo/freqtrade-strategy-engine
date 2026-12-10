"""Run a project-selected analysis command with a bounded JSON exchange."""

from __future__ import annotations

import contextlib
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .dispatch import mark_dispatch
from .execution import analysis_report, operator_environment
from .native import _atomic_write
from .process_scope import protect_tree
from .spec import (
    MAX_SPEC_BYTES,
    ValidationError,
    digest,
    encode_json,
    exact_object,
    parse_json,
)

MAX_REQUEST_BYTES = 2 * MAX_SPEC_BYTES
MAX_RECEIPT_BYTES = MAX_SPEC_BYTES + 1024
FAILURES = {"command_unavailable", "command_failed", "timed_out", "response_too_large", "invalid_response"}
LAUNCH_MARKER = ".fse-launch"


@dataclass(frozen=True)
class AnalysisOutcome:
    report: dict[str, Any] | None
    failure: str | None


def _request(job: dict[str, Any], result: dict[str, Any], attempt_id: str) -> str:
    native = result["native"]
    metrics = {field: native[field] for field in ("kind", "strategy", "statistics", "coverage", "result", "gate_checks")
               if field in native}
    return encode_json({
        "schema_version": 1, "job_id": job["job_id"], "attempt_id": attempt_id,
        "input_sha256": job["input_sha256"], "result_sha256": result["result_sha256"],
        "spec": job["spec"], "native": metrics,
    })


def prepare_analysis(work: Path, job: dict[str, Any], result: dict[str, Any],
                     argv: list[str], timeout_seconds: int, attempt_id: str) -> None:
    body = _request(job, result, attempt_id).encode("ascii")
    if len(body) > MAX_REQUEST_BYTES:
        raise ValidationError("Automatic analysis input exceeds 512 KiB.")
    _atomic_write(work / "request.json", body)
    _atomic_write(work / "recipe.json", encode_json({"argv": argv, "timeout_seconds": timeout_seconds}).encode("ascii"))


def start_analysis(work: Path) -> subprocess.Popen[bytes]:
    options: dict[str, Any] = {
        "cwd": work, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
        "env": operator_environment(worker=True),
    }
    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return subprocess.Popen([sys.executable, "-m", "fse.analysis_runner"], **options)


def _command(work: Path, argv: list[str], timeout_seconds: int, *,
             cwd: Path | None = None) -> tuple[bytes | None, str | None]:
    program = argv[0]
    if cwd is not None and not Path(program).is_absolute() and ("/" in program or "\\" in program):
        program = str(cwd / program)
    binary = shutil.which(program)
    if binary is None or (sys.platform == "win32" and Path(binary).suffix.lower() != ".exe"):
        return None, "command_unavailable"
    options: dict[str, Any] = {}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        with (work / "request.json").open("rb") as request:
            process = subprocess.Popen(
                [str(Path(binary).absolute()), *argv[1:]], cwd=cwd or work, env=operator_environment(),
                stdin=request, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **options,
            )
    except OSError:
        return None, "command_unavailable"
    pipe = process.stdout
    assert pipe is not None
    output: queue.Queue[bytes | None] = queue.Queue(maxsize=1)

    def read_output() -> None:
        try:
            with pipe:
                output.put(pipe.read(MAX_SPEC_BYTES + 1))
        except OSError:
            output.put(None)

    threading.Thread(target=read_output, daemon=True).start()
    expires = time.monotonic() + timeout_seconds
    try:
        raw = output.get(timeout=max(0, expires - time.monotonic()))
        if raw is not None and len(raw) > MAX_SPEC_BYTES:
            return None, "response_too_large"
        if process.wait(timeout=max(0, expires - time.monotonic())) != 0 or raw is None:
            return None, "command_failed"
        return raw, None
    except (queue.Empty, subprocess.TimeoutExpired):
        return None, "timed_out"
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            process.wait()


def _bounded_read(path: Path, limit: int) -> bytes:
    if path.resolve() != path:
        raise ValidationError("Automatic analysis receipt escaped its work directory.")
    with path.open("rb") as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValidationError("Automatic analysis receipt is too large.")
    return raw


def _run(work: Path) -> None:
    raw_request = _bounded_read(work / "request.json", MAX_REQUEST_BYTES)
    raw_recipe = _bounded_read(work / "recipe.json", MAX_SPEC_BYTES)
    request = parse_json(raw_request)
    recipe = exact_object(parse_json(raw_recipe), "argv", "timeout_seconds")
    protect_tree(f'analysis-{request["attempt_id"]}')
    if not mark_dispatch(work / LAUNCH_MARKER, f"started:{os.getpid()}"):
        return
    raw_report, failure = _command(work, recipe["argv"], recipe["timeout_seconds"])
    report = None
    if raw_report is not None:
        try:
            report = analysis_report(raw_report)
            if len(encode_json(report)) > MAX_SPEC_BYTES:
                raise ValidationError("Automatic analysis report exceeds 256 KiB after encoding.")
            if any(report[key] != request[key] for key in ("input_sha256", "result_sha256")):
                raise ValidationError("Analysis response identifies a different result.")
        except ValidationError:
            report, failure = None, "invalid_response"
    payload = {"request_sha256": digest(raw_request.decode("ascii")), "recipe_sha256": digest(raw_recipe.decode("ascii")),
               "report": report, "failure": failure}
    receipt = {**payload, "sha256": digest(encode_json(payload))}
    _atomic_write(work / "terminal.json", encode_json(receipt).encode("ascii"))
    if sys.platform != "win32" and failure in {"timed_out", "response_too_large"}:
        os.killpg(os.getpgrp(), signal.SIGKILL)


def collect_analysis(work: Path, job: dict[str, Any], result: dict[str, Any],
                     attempt_id: str, recipe_sha256: str) -> AnalysisOutcome | None:
    path = work / "terminal.json"
    if not path.exists():
        return None
    receipt = exact_object(parse_json(_bounded_read(path, MAX_RECEIPT_BYTES)),
                           "request_sha256", "recipe_sha256", "report", "failure", "sha256")
    checksum = receipt.pop("sha256")
    if (checksum != digest(encode_json(receipt))
            or receipt["request_sha256"] != digest(_request(job, result, attempt_id))
            or receipt["recipe_sha256"] != recipe_sha256):
        raise ValidationError("Automatic analysis receipt does not match the claimed input, result, and recipe.")
    report, failure = receipt["report"], receipt["failure"]
    if failure is not None:
        if not isinstance(failure, str) or failure not in FAILURES or report is not None:
            raise ValidationError("Invalid automatic analysis failure receipt.")
    else:
        report = analysis_report(encode_json(report).encode("ascii"))
        if report["input_sha256"] != job["input_sha256"] or report["result_sha256"] != result["result_sha256"]:
            raise ValidationError("Automatic analysis report belongs to another result.")
    return AnalysisOutcome(report, failure)


if __name__ == "__main__":
    _run(Path.cwd().resolve(strict=True))
