"""Isolated native Freqtrade backtests and byte-verified receipts."""

from __future__ import annotations

import contextlib
import csv
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from .archive import MAX_ARTIFACT_BYTES, MAX_BUNDLE_BYTES, MAX_HYPEROPT_BYTES, artifact_limit
from .dispatch import mark_dispatch
from .spec import DIGEST, ValidationError, digest, encode_json, parse_json

_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_STRATEGY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_VERSION = re.compile(rb"^Freqtrade Version:[ \t]*freqtrade[ \t]+(\S+)", re.MULTILINE)
_ROLES = {"strategy", "config", "data", "dependency", "parameters", "search", "research"}
_ALLOWED_OPTIONS = {"timerange", "data_dir", "fee", "freqtrade_version"}
_NATIVE_KINDS = {"backtest": "backtesting", "hyperopt": "hyperopt",
                 "lookahead": "lookahead-analysis", "recursive": "recursive-analysis"}
_KIND_OPTIONS = {
    "backtest": set(),
    "hyperopt": {"hyperopt_loss", "spaces", "epochs", "job_workers", "random_state",
                 "min_trades", "early_stop", "analyze_per_epoch", "ignore_missing_spaces"},
    "lookahead": {"minimum_trade_amount", "targeted_trade_amount", "allow_limit_orders"},
    "recursive": {"startup_candle"},
}
_HYPEROPT_REQUIRED = {"hyperopt_loss", "spaces", "epochs", "job_workers", "random_state"}
_WORKERS_RE = re.compile(r"Effective number of parallel workers used:\s*(\d+)")
_SAVED_RE = re.compile(r"(\d+) epochs? saved to\s+(['\"])([^\r\n'\"]+\.fthypt)\2\.")
_SKIPPED_RE = re.compile(r"(\d+) epochs? skipped due to duplicate parameters\.")
_EARLY_STOP_RE = re.compile(r"Early stopping after (\d+) epochs")
_NONFINITE = object()
LAUNCH_MARKER = ".fse-launch"


@dataclass(frozen=True)
class NativeOutcome:
    success: bool
    metadata: dict[str, Any]
    files: dict[str, bytes]


def _read_artifact(path: Path, remaining: int, *, expected_sha256: str | None = None,
                   hyperopt: bool = False) -> bytes:
    """Verify the opened object and each bounded read against its frozen identity."""
    limit = min(remaining, artifact_limit(f"result/{path.name}", "result") if hyperopt else MAX_ARTIFACT_BYTES)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or path.resolve(strict=True) != path.absolute():
        raise ValidationError("Native evidence must be a regular file without redirection.")
    if before.st_size > limit:
        raise ValidationError("The native evidence exceeds the input or result bundle capacity.")
    hashed = hashlib.sha256()
    with path.open("rb") as source:
        handle = os.fstat(source.fileno())
        if not os.path.samestat(before, handle):
            raise ValidationError("Native evidence changed before it was opened.")
        buffer = BytesIO()
        while buffer.tell() < before.st_size:
            chunk = source.read(min(1024 * 1024, before.st_size - buffer.tell()))
            if not chunk:
                raise ValidationError("Native evidence ended before its declared size.")
            hashed.update(chunk)
            buffer.write(chunk)
        after = path.lstat()
        if (source.read(1) or not os.path.samestat(before, after)
                or (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise ValidationError("Native evidence changed while it was being read.")
    if expected_sha256 is not None and hashed.hexdigest() != expected_sha256:
        raise ValidationError("Native artifact bytes changed during receipt collection.")
    return buffer.getvalue()


def _safe_path(value: Any, label: str) -> PurePosixPath:
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError(f"{label} must be a relative slash-separated path")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ValueError(f"{label} must stay inside the frozen input tree")
    return path


def _validate_config(raw: bytes) -> None:
    config = parse_json(raw)
    if not isinstance(config, dict):
        raise ValidationError("Declared config must be a JSON object")
    if any(key in config for key in ("add_config_files", "config_files", "include", "includes")):
        raise ValueError("External config includes are not allowed")
    if "db_url" in config:
        raise ValueError("Declared config must not select a database")
    if config.get("dry_run") is not True or config.get("strategy_list"):
        raise ValueError("Backtest configuration must use dry_run and a single frozen strategy")
    exchange = config.get("exchange", {})
    if isinstance(exchange, dict) and any(
        key in exchange and exchange[key] not in (None, "", False)
        for key in ("key", "api_key", "apiKey", "secret", "password", "uid", "token")
    ):
        raise ValueError("Declared config contains exchange credentials")
    api = config.get("api_server", {})
    if isinstance(api, dict) and api.get("enabled") is True:
        raise ValueError("Declared config enables the API server")
    secret_keys = {
        "api_key", "apikey", "secret", "password", "jwt_secret_key", "jwtsecretkey",
        "ws_token", "wstoken", "token", "private_key", "privatekey", "access_key",
        "accesskey", "wallet_address", "walletaddress", "uid", "account_id", "accountid",
        "login", "twofa", "webhook_url", "chat_id", "authorization", "proxy-authorization", "cookie", "x-api-key",
    }

    def scan(value: Any, parent: str = "") -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = str(key).lower()
                if ((normalized in secret_keys or (parent.lower() == "webhook" and normalized == "url"))
                        and child not in (None, "", False)):
                    raise ValueError("Declared config contains credentials")
                scan(child, str(key))
        elif isinstance(value, list):
            for child in value:
                scan(child, parent)
        elif isinstance(value, str) and "://" in value and urlsplit(value).username is not None:
            raise ValueError("Declared config contains credentials in a URL")

    scan(config)


def _spec_files(spec: dict[str, Any], supplied: dict[str, bytes] | None = None,
                root: Path | None = None) -> tuple[dict[str, bytes], dict[str, Any]]:
    if not isinstance(spec, dict):
        raise ValidationError("Frozen spec must be an object")
    execution = spec.get("execution")
    if (not isinstance(execution, dict) or not isinstance(execution.get("kind"), str)
            or execution["kind"] not in _NATIVE_KINDS
            or execution.get("engine") != "freqtrade"):
        raise ValueError("Unsupported Freqtrade native execution kind")
    kind = execution["kind"]
    declared_options = execution.get("options")
    if (not isinstance(declared_options, dict)
            or declared_options.keys() - (_ALLOWED_OPTIONS | _KIND_OPTIONS[kind])):
        raise ValueError(f"Unsupported {kind} options")
    options = dict(declared_options)
    if "timerange" in options and (not isinstance(options["timerange"], str) or not options["timerange"]):
        raise ValueError("timerange must be a nonempty string")
    if "fee" in options:
        fee = options["fee"]
        if type(fee) not in (int, Decimal) or not Decimal(fee).is_finite() or not 0 <= fee <= 1:
            raise ValueError("fee must be a ratio from 0 to 1")
    if "freqtrade_version" in options and (not isinstance(options["freqtrade_version"], str)
                                            or not options["freqtrade_version"].strip()):
        raise ValueError("freqtrade_version must be a nonempty version string")
    if kind != "backtest":
        if options.get("freqtrade_version", "2026.10") != "2026.10":
            raise ValueError("Native analysis and hyperopt require Freqtrade 2026.10")
        options["freqtrade_version"] = "2026.10"
    if kind in {"lookahead", "recursive"} and not options.get("timerange"):
        raise ValueError(f"{kind} requires a frozen timerange")
    if kind == "recursive" and "fee" in options:
        raise ValueError("recursive-analysis does not support --fee")
    if kind == "hyperopt":
        if not options.keys() >= _HYPEROPT_REQUIRED:
            raise ValueError("hyperopt requires loss, spaces, epochs, workers and random state")
        if not isinstance(options["hyperopt_loss"], str) or not _STRATEGY.fullmatch(options["hyperopt_loss"]):
            raise ValueError("hyperopt_loss must be a class name")
        spaces = options["spaces"]
        if (not isinstance(spaces, list) or not spaces or any(not isinstance(s, str)
                or not _STRATEGY.fullmatch(s) for s in spaces) or len(spaces) != len(set(spaces))):
            raise ValueError("spaces must be a nonempty list of distinct space names")
        for field, minimum in (("epochs", 1), ("job_workers", 1), ("random_state", 1),
                               ("min_trades", 1), ("early_stop", 0)):
            if field in options and (type(options[field]) is not int or options[field] < minimum):
                raise ValueError(f"{field} must be an integer >= {minimum}")
        for field in ("analyze_per_epoch", "ignore_missing_spaces"):
            if field in options and type(options[field]) is not bool:
                raise ValueError(f"{field} must be boolean")
        options.setdefault("min_trades", 1)
        options.setdefault("early_stop", 0)
        options.setdefault("analyze_per_epoch", False)
        options.setdefault("ignore_missing_spaces", False)
    if kind == "lookahead":
        if not {"minimum_trade_amount", "targeted_trade_amount"} <= options.keys():
            raise ValueError("lookahead requires frozen minimum and targeted trade counts")
        for field in ("minimum_trade_amount", "targeted_trade_amount"):
            if type(options[field]) is not int or options[field] <= 0:
                raise ValueError(f"{field} must be a positive integer")
        if options["targeted_trade_amount"] < options["minimum_trade_amount"]:
            raise ValueError("targeted_trade_amount cannot be less than minimum_trade_amount")
        if "allow_limit_orders" in options and type(options["allow_limit_orders"]) is not bool:
            raise ValueError("allow_limit_orders must be boolean")
        options.setdefault("allow_limit_orders", False)
    if kind == "recursive" and "startup_candle" in options:
        candles = options["startup_candle"]
        if (not isinstance(candles, list) or not candles or any(type(x) is not int or x <= 0 for x in candles)
                or len(candles) != len(set(candles))):
            raise ValueError("startup_candle must be a nonempty list of distinct positive integers")

    candidate = spec.get("candidate")
    if not isinstance(candidate, dict):
        raise ValidationError("candidate must be an object")
    entrypoint = candidate.get("entrypoint")
    if not isinstance(entrypoint, str) or not _STRATEGY.fullmatch(entrypoint):
        raise ValueError("candidate.entrypoint must be a Freqtrade strategy class name")
    parameters = candidate.get("parameters", {})
    if not isinstance(parameters, dict):
        raise ValidationError("candidate.parameters must be an object")

    entries = spec.get("inputs")
    if not isinstance(entries, list) or not entries:
        raise ValueError("inputs must be a nonempty list")
    contents: dict[str, bytes] = {}
    roles: dict[str, list[str]] = {}
    remaining = MAX_BUNDLE_BYTES
    for item in entries:
        if not isinstance(item, dict) or set(item) != {"role", "path", "sha256"}:
            raise ValueError("Each frozen input needs exactly role, path and sha256")
        role = item["role"]
        if role not in _ROLES:
            raise ValueError("Unsupported frozen input role")
        rel = _safe_path(item["path"], "input.path").as_posix()
        if PurePosixPath(rel).parts[0].casefold() in {".fse", ".git"}:
            raise ValueError("FSE state and Git metadata cannot be staged as native inputs")
        expected = item["sha256"]
        if not isinstance(expected, str) or not DIGEST.fullmatch(expected):
            raise ValueError("input.sha256 must be a lowercase SHA-256 digest")
        if rel in contents:
            raise ValueError("Frozen input paths must be unique")
        if supplied is not None:
            if rel not in supplied or not isinstance(supplied[rel], bytes):
                raise ValueError("A frozen input is missing from the supplied bundle")
            raw = supplied[rel]
        else:
            assert root is not None
            source = (root / Path(*PurePosixPath(rel).parts)).resolve(strict=True)
            if (not source.is_relative_to(root) or not source.is_file()
                    or source.relative_to(root).parts[0].casefold() in {".fse", ".git"}):
                raise ValueError("A frozen input is not a regular file inside the project")
            raw = _read_artifact(source, remaining)
        remaining -= len(raw)
        if remaining < 0 or len(raw) > MAX_ARTIFACT_BYTES:
            raise ValidationError("The frozen bundle exceeds the native input capacity.")
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError(f"Frozen input byte hash changed: {rel}")
        contents[rel] = raw
        roles.setdefault(role, []).append(rel)

    if len(roles.get("strategy", [])) != 1 or len(roles.get("config", [])) != 1 or not roles.get("data"):
        raise ValueError("A backtest needs exactly one strategy, one config and at least one data input")
    config_path = roles["config"][0]
    _validate_config(contents[config_path])
    strategy_path = roles["strategy"][0]

    data_dir = options.get("data_dir")
    if data_dir is None:
        parents = [PurePosixPath(path).parent.as_posix() for path in roles["data"]]
        common = Path(os.path.commonpath(parents)).as_posix()
        data_dir = "" if common == "." else common
    if data_dir != "":
        data_dir = _safe_path(data_dir, "execution.options.data_dir").as_posix()
        if not all(path.startswith(data_dir + "/") for path in roles["data"]):
            raise ValueError("data_dir must contain all declared market inputs")
    options["data_dir"] = data_dir

    expected_sidecar = PurePosixPath(strategy_path).with_suffix(".json").as_posix()
    if parameters or expected_sidecar in contents or roles.get("parameters"):
        if roles.get("parameters") != [expected_sidecar]:
            raise ValueError("Frozen parameters need exactly one same-directory parameters sidecar")
        sidecar = parse_json(contents[expected_sidecar])
        if (not isinstance(sidecar, dict) or sidecar.get("strategy_name") != entrypoint
                or type(sidecar.get("ft_stratparam_v")) is not int or sidecar["ft_stratparam_v"] != 1
                or encode_json(sidecar.get("params")) != encode_json(parameters)):
            raise ValueError("Frozen candidate parameters do not match the Freqtrade parameters sidecar")
    if roles.get("search"):
        from .search_jobs import validate_search_input

        if len(roles["search"]) != 1:
            raise ValidationError("A native job can bind only one frozen search run.")
        validate_search_input(spec, contents[roles["search"][0]])
    return contents, {"config": config_path, "strategy": strategy_path, "entrypoint": entrypoint,
                      "kind": kind, "options": options}


def freeze_backtest(root: Path, spec: dict[str, Any]) -> dict[str, bytes]:
    """Read and re-hash frozen spec inputs without returning undeclared files."""
    root = root.resolve(strict=True)
    files, _ = _spec_files(spec, root=root)
    return files


def _atomic_write(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(name)


def prepare_workspace(work: Path, spec: dict[str, Any], files: dict[str, bytes], job_id: str,
                      input_sha256: str, executable: str) -> None:
    """Materialize a validated frozen bundle into an allocated .fse job directory."""
    work = Path(work)
    if not work.is_dir():
        raise ValueError("work must be an allocated job directory")
    work = work.resolve(strict=True)
    if not any(parent.name == ".fse" for parent in work.parents):
        raise ValueError("work must be located under a .fse directory")
    if not _JOB_ID.fullmatch(job_id) or digest(encode_json(spec)) != input_sha256:
        raise ValueError("Invalid job identity")
    if not isinstance(executable, str) or not executable or "\x00" in executable:
        raise ValueError("executable must be a nonempty command path")
    inputs = work / "inputs"
    for rel, raw in files.items():
        _safe_path(rel, "staged input")
        _atomic_write(inputs.joinpath(*PurePosixPath(rel).parts), raw)
    (work / "userdir" / "strategies").mkdir(parents=True)
    (work / "out").mkdir()
    request = {
        "schema_version": 1, "job_id": job_id, "input_sha256": input_sha256,
        "spec": spec, "executable": executable,
    }
    _atomic_write(work / "request.json", encode_json(request).encode("ascii"))


def _worker_environment(*, worker: bool = False) -> dict[str, str]:
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR",
               "HOME", "USERPROFILE", "PYTHONUSERBASE"}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    tuning = {"BLIS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS", "OMP_NUM_THREADS",
              "OPENBLAS_NUM_THREADS", "PYTHONFAULTHANDLER"}
    env.update({key: value for key, value in os.environ.items()
                if key.upper() in tuning and re.fullmatch(r"[1-9][0-9]{0,3}", value)})
    if worker:
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def start_worker(work: Path) -> subprocess.Popen[bytes]:
    """Start this module's independent command runner with no inherited secrets."""
    work = Path(work).resolve(strict=True)
    if not (work / "request.json").is_file() or not any(p.name == ".fse" for p in work.parents):
        raise ValueError("No prepared .fse native job exists at work")
    log = (work / "out" / "freqtrade.log").open("ab")
    kwargs: dict[str, Any] = {
        "cwd": work, "stdin": subprocess.DEVNULL, "stdout": log, "stderr": subprocess.STDOUT,
        "env": _worker_environment(worker=True), "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        return subprocess.Popen([sys.executable, "-m", "fse.native", "--worker"], **kwargs)
    finally:
        log.close()


def _artifact_hashes(out: Path) -> dict[str, str]:
    hashes = {}
    for path in sorted(out.rglob("*")):
        if not path.is_file() or path in {out / "terminal.json", out / LAUNCH_MARKER}:
            continue
        if path.resolve() != path:
            raise ValidationError("Native artifacts must be regular files inside the execution directory.")
        with path.open("rb") as stream:
            hashes[path.relative_to(out).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return hashes


def interrupted_artifacts(work: Path) -> dict[str, bytes]:
    """Recover bytes already written by an exited worker as failure evidence."""
    folders = {"result/": work / "out", "result/hyperopt_partial/": work / "userdir" / "hyperopt_results"}
    files: dict[str, bytes] = {}
    remaining = MAX_BUNDLE_BYTES - 2**20
    for prefix, directory in folders.items():
        for name in _artifact_hashes(directory):
            raw = _read_artifact(directory / name, remaining)
            remaining -= len(raw)
            files[prefix + name] = raw
    return files


def _request(work: Path) -> dict[str, Any]:
    request = parse_json((work / "request.json").read_bytes())
    if (not isinstance(request, dict) or request.get("schema_version") != 1
            or digest(encode_json(request.get("spec"))) != request.get("input_sha256")):
        raise ValidationError("Native request does not match the frozen specification.")
    return request


def _staged_inputs(work: Path, spec: dict[str, Any]) -> dict[str, Any]:
    inputs = work / "inputs"
    files = {}
    remaining = MAX_BUNDLE_BYTES
    for path in inputs.rglob("*"):
        if path.resolve() != path:
            raise ValidationError("Staged input paths must stay inside the execution directory.")
        if path.is_file():
            raw = _read_artifact(path, remaining)
            remaining -= len(raw)
            files[path.relative_to(inputs).as_posix()] = raw
    validated, details = _spec_files(spec, supplied=files)
    if files.keys() != validated.keys():
        raise ValidationError("Staged input directory contains an undeclared file.")
    return details


def _native_arguments(work: Path, binary: Path, details: dict[str, Any]) -> list[str]:
    """Build argv solely from the frozen, typed Freqtrade 2026.10 options."""
    kind, options = details["kind"], details["options"]
    args = [
        str(binary), _NATIVE_KINDS[kind], "--config", str(work / "inputs" / details["config"]),
        "--userdir", str(work / "userdir"), "--datadir", str(work / "inputs" / options["data_dir"]),
        "--strategy-path", str(work / "inputs" / PurePosixPath(details["strategy"]).parent),
        "--strategy", details["entrypoint"],
    ]
    if kind == "backtest":
        args += ["--cache", "none", "--export", "trades", "--backtest-directory", str(work / "out")]
    else:
        args.append("--no-color")
    if options.get("timerange"):
        args += ["--timerange", options["timerange"]]
    if "fee" in options:
        args += ["--fee", str(options["fee"])]
    if kind == "hyperopt":
        args += [
            "--hyperopt-loss", options["hyperopt_loss"], "--spaces", *options["spaces"],
            "--epochs", str(options["epochs"]), "--job-workers", str(options["job_workers"]),
            "--random-state", str(options["random_state"]), "--min-trades", str(options["min_trades"]),
            "--disable-param-export",
        ]
        if options["early_stop"] > 0:
            args += ["--early-stop", str(options["early_stop"])]
        if options["analyze_per_epoch"]:
            args.append("--analyze-per-epoch")
        if options["ignore_missing_spaces"]:
            args.append("--ignore-missing-spaces")
    elif kind == "lookahead":
        args += [
            "--minimum-trade-amount", str(options["minimum_trade_amount"]),
            "--targeted-trade-amount", str(options["targeted_trade_amount"]),
            "--lookahead-analysis-exportfilename", str(work / "out" / "lookahead.csv"),
            "--backtest-directory", str(work / "out"),
        ]
        if options["allow_limit_orders"]:
            args.append("--allow-limit-orders")
    elif kind == "recursive" and "startup_candle" in options:
        args += ["--startup-candle", *(str(c) for c in options["startup_candle"])]
    return args


def _archive_hyperopt_results(work: Path) -> None:
    """Copy the native JSONL result and its index; never load optimizer pickle data."""
    source = work / "userdir" / "hyperopt_results"
    index = source / ".last_result.json"
    if not index.is_file() or index.is_symlink():
        return
    raw = index.read_bytes()
    listing = parse_json(raw)
    name = listing.get("latest_hyperopt") if isinstance(listing, dict) else None
    if (not isinstance(name, str) or PurePosixPath(name).name != name
            or not name.endswith(".fthypt") or "\\" in name):
        raise ValidationError("Native Hyperopt index must name a local .fthypt file")
    result = source / name
    if not result.is_file() or result.is_symlink():
        raise ValidationError("Native Hyperopt result is missing or is a link")
    _atomic_write(work / "out" / ".last_result.json", raw)
    _atomic_write(work / "out" / name, _read_artifact(result, MAX_HYPEROPT_BYTES, hyperopt=True))


def _hyperopt_execution(log: bytes) -> dict[str, Any]:
    text = log.decode("utf-8", errors="replace")
    workers = _WORKERS_RE.findall(text)
    saved = _SAVED_RE.findall(text)
    skipped = _SKIPPED_RE.findall(text)
    stopped = _EARLY_STOP_RE.findall(text)
    return {
        "effective_workers": int(workers[0]) if len(workers) == 1 else None,
        "logged_saved_epochs": int(saved[0][0]) if len(saved) == 1 else None,
        "logged_skipped_epochs": sum(int(value) for value in skipped),
        "early_stopped_after": int(stopped[0]) if len(stopped) == 1 else None,
        "logged_result_path": saved[0][2] if len(saved) == 1 else None,
    }


def _run_worker(work: Path) -> None:
    request = _request(work)
    out = work / "out"
    if not mark_dispatch(out / LAUNCH_MARKER, f"started:{os.getpid()}"):
        return
    status = 1
    native_exit = None
    error = None
    started_at = datetime.now(UTC).isoformat()
    engine_version = None
    spec = request["spec"]
    kind = spec["execution"]["kind"]
    native_execution = None
    try:
        (out / "freqtrade.log").touch(exist_ok=True)
        details = _staged_inputs(work, spec)
        options = details["options"]
        env = _worker_environment()
        binary = Path(request["executable"])
        if not binary.is_absolute():
            found = shutil.which(str(binary), path=env.get("PATH"))
            if found is None:
                raise ValidationError("Native executable was not found on the worker PATH.")
            binary = Path(found).resolve(strict=True)
        args = _native_arguments(work, binary, details)
        version = subprocess.run([str(binary), "--version"], cwd=work, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20, check=False)
        _atomic_write(out / "engine-version.txt", version.stdout)
        match = _VERSION.search(version.stdout)
        if version.returncode or match is None:
            raise ValidationError("Could not verify the Freqtrade version.")
        engine_version = match.group(1).decode("ascii")
        if "freqtrade_version" in options and options["freqtrade_version"] != engine_version:
            raise ValidationError("The installed Freqtrade version differs from the frozen specification.")
        with binary.open("rb") as stream:
            executable_sha = hashlib.file_digest(stream, "sha256").hexdigest()
        launch = {"argv": args, "executable_sha256": executable_sha, "started_at": started_at}
        _atomic_write(out / "launch.json", encode_json(launch).encode("ascii"))
        with (out / "freqtrade.log").open("ab") as log:
            completed = subprocess.run(args, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=subprocess.STDOUT, check=False)
        native_exit = status = completed.returncode
        if kind == "hyperopt":
            _archive_hyperopt_results(work)
            native_execution = _hyperopt_execution((out / "freqtrade.log").read_bytes())
        if status == 0:
            _staged_inputs(work, spec)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = str(exc) if isinstance(exc, ValidationError) else type(exc).__name__
        status = 1
    receipt = {
        "schema_version": 1, "job_id": request.get("job_id"),
        "input_sha256": request.get("input_sha256"), "state": "succeeded" if status == 0 else "failed",
        "exit_code": status, "native_exit_code": native_exit, "error": error,
        "artifacts": _artifact_hashes(out), "freqtrade_version": engine_version,
        "started_at": started_at, "ended_at": datetime.now(UTC).isoformat(),
    }
    if kind != "backtest":
        receipt["kind"] = kind
        receipt["native_execution"] = native_execution
    _atomic_write(out / "terminal.json", encode_json(receipt).encode("ascii"))


def result_statistics(raw: bytes, filename: str, strategy_name: str, strategy_sha256: str) -> dict[str, Any]:
    """Read the Freqtrade ZIP's primary statistics and verify its strategy copy."""
    stem = PurePosixPath(filename).stem
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            members = archive.namelist()
            if len(members) != len(set(members)):
                raise ValidationError("Backtest ZIP has duplicate member names.")
            source_member, json_member = f"{stem}_{strategy_name}.py", f"{stem}.json"
            if any(archive.getinfo(name).file_size > MAX_ARTIFACT_BYTES for name in (source_member, json_member)):
                raise ValidationError("Primary ZIP member exceeds the native result capacity.")
            exported = archive.read(source_member)
            if hashlib.sha256(exported).hexdigest() != strategy_sha256:
                raise ValidationError("Backtest ZIP contains a different strategy source.")
            # Unused Freqtrade statistics can be nonfinite. Selected values are checked below.
            result = json.loads(archive.read(json_member), parse_float=Decimal)
            stats = result["strategy"][strategy_name]
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError, zipfile.BadZipFile, OSError, RuntimeError):
        raise ValidationError("The Freqtrade ZIP does not contain the expected strategy and primary result.") from None
    numbers = ("profit_total_abs", "profit_total", "max_drawdown_account")
    if (not isinstance(stats, dict) or stats.get("strategy_name") != strategy_name
            or type(stats.get("total_trades")) is not int or stats["total_trades"] < 0
            or not isinstance(stats.get("stake_currency"), str) or not stats["stake_currency"]
            or any(type(stats.get(field)) not in (int, Decimal) or not Decimal(stats[field]).is_finite()
                   for field in numbers)):
        raise ValidationError("The native result has incomplete or invalid strategy statistics.")
    metrics = {key: stats[key] for key in (*numbers, "total_trades", "stake_currency")}
    labels = {key: stats[key] for key in ("timeframe", "timerange") if isinstance(stats.get(key), str)}
    timestamps = {key: stats[key] for key in ("backtest_start_ts", "backtest_end_ts") if type(stats.get(key)) is int}
    return {**metrics, **labels, **timestamps}


def _hyperopt_result(raw: bytes, options: dict[str, Any], native_execution: dict[str, Any]) -> dict[str, Any]:
    """Read Freqtrade 2026.10 .fthypt JSONL without pickle or executable decoders."""
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValidationError("Native .fthypt has duplicate JSON fields")
            result[key] = value
        return result

    completed = 0
    last_epoch = 0
    seen_epochs: set[int] = set()
    invalid_losses = 0
    best = None
    for line in BytesIO(raw):
        if not line.strip():
            raise ValidationError("Native .fthypt contains an empty epoch")
        try:
            # Freqtrade writes NaN for some *unused* metrics. Map these to null, then
            # require finite selected loss and metrics before using them.
            epoch = json.loads(line, parse_float=Decimal, parse_constant=lambda _: _NONFINITE,
                               object_pairs_hook=unique_object)
        except (ValueError, UnicodeError, RecursionError):
            raise ValidationError("Native .fthypt contains an invalid JSON epoch") from None
        if (not isinstance(epoch, dict) or type(epoch.get("fthypt_fileversion")) is not int
                or epoch["fthypt_fileversion"] != 2 or type(epoch.get("current_epoch")) is not int
                or epoch["current_epoch"] < 1 or epoch["current_epoch"] in seen_epochs
                or type(epoch.get("is_best")) is not bool or not isinstance(epoch.get("params_dict"), dict)):
            raise ValidationError("Native .fthypt epoch is incomplete or duplicated")
        current = epoch["current_epoch"]
        seen_epochs.add(current)
        completed += 1
        last_epoch = max(last_epoch, current)
        loss = epoch.get("loss")
        if not isinstance(loss, int | Decimal) or isinstance(loss, bool) or not Decimal(loss).is_finite():
            invalid_losses += 1
            continue
        params = epoch["params_dict"]
        try:
            encode_json(params)
        except (TypeError, ValueError, RecursionError):
            raise ValidationError("Native .fthypt contains invalid parameter values")
        if epoch["is_best"] and (best is None or loss < best["loss"]):
            metrics = epoch.get("results_metrics")
            selected = {}
            if isinstance(metrics, dict):
                for key in ("profit_total", "profit_total_abs", "max_drawdown_account", "total_trades"):
                    value = metrics.get(key)
                    if isinstance(value, int | Decimal) and not isinstance(value, bool) and Decimal(value).is_finite():
                        selected[key] = value
                if isinstance(metrics.get("stake_currency"), str):
                    selected["stake_currency"] = metrics["stake_currency"]
            best = {"epoch": current, "loss": loss, "parameters": params, "statistics": selected}
    if not completed or last_epoch > options["epochs"] or completed > options["epochs"]:
        raise ValidationError("Native .fthypt does not fit the frozen epoch budget")
    if (native_execution.get("logged_saved_epochs") != completed
            or type(native_execution.get("effective_workers")) is not int
            or native_execution["effective_workers"] < 1
            or native_execution["effective_workers"] > options["job_workers"]):
        raise ValidationError("Native saved epoch or effective worker receipt cannot be verified")
    skipped = native_execution.get("logged_skipped_epochs")
    stopped = native_execution.get("early_stopped_after")
    if (type(skipped) is not int or skipped < 0 or (stopped is not None and
            (type(stopped) is not int or stopped < 1 or stopped > options["epochs"]))):
        raise ValidationError("Native Hyperopt stop and skip receipts are invalid")
    return {
        "coverage": {
            "status": "complete" if completed == options["epochs"] else "partial",
            "requested_epochs": options["epochs"], "saved_epochs": completed, "last_epoch": last_epoch,
            "skipped_duplicate_epochs": skipped, "early_stopped_after": stopped,
            "requested_workers": options["job_workers"],
            "effective_workers": native_execution["effective_workers"],
            "invalid_loss_epochs": invalid_losses,
        },
        "result": {"best_epoch": best, "eligible_best_found": best is not None},
    }


def _lookahead_result(raw: bytes, strategy: str, filename: str,
                      options: dict[str, Any]) -> dict[str, Any]:
    """Read the native lookahead CSV; an empty export has insufficient coverage."""
    try:
        reader = csv.DictReader(raw.decode("utf-8-sig").splitlines())
        required = {"filename", "strategy", "has_bias", "total_signals", "biased_entry_signals",
                    "biased_exit_signals", "biased_indicators"}
        if reader.fieldnames is None or not required <= set(reader.fieldnames):
            raise ValidationError("Native lookahead CSV has unexpected columns")
        rows = list(reader)
    except (UnicodeError, csv.Error):
        raise ValidationError("Native lookahead CSV is unreadable") from None
    if not rows:
        return {
            "coverage": {"status": "insufficient_evidence", "rows": 0,
                         "minimum_trade_amount": options["minimum_trade_amount"],
                         "targeted_trade_amount": options["targeted_trade_amount"]},
            "result": {"has_bias": None, "reason": "native_export_has_no_evaluable_strategy"},
        }
    if (len(rows) != 1 or None in rows[0] or any(value is None for value in rows[0].values())
            or rows[0]["filename"] != filename or rows[0]["strategy"] != strategy):
        raise ValidationError("Native lookahead CSV does not match the frozen strategy")
    row = rows[0]
    flag = row["has_bias"].strip().lower()
    if flag not in {"true", "false"}:
        raise ValidationError("Native lookahead bias result is not boolean")
    values = {}
    for key in ("total_signals", "biased_entry_signals", "biased_exit_signals"):
        raw_value = row[key]
        if not isinstance(raw_value, str) or not raw_value.isdecimal():
            raise ValidationError("Native lookahead signal counts are invalid")
        values[key] = int(raw_value)
    if (values["total_signals"] <= options["minimum_trade_amount"]
            or values["biased_entry_signals"] > values["total_signals"]
            or values["biased_exit_signals"] > values["total_signals"]):
        raise ValidationError("Native lookahead CSV lacks the declared minimum coverage")
    return {
        "coverage": {"status": "evaluated" if values["total_signals"] >= options["targeted_trade_amount"]
                     else "partial", "rows": 1,
                     "minimum_trade_amount": options["minimum_trade_amount"],
                     "targeted_trade_amount": options["targeted_trade_amount"],
                     "total_signals": values["total_signals"]},
        "result": {"has_bias": flag == "true", "biased_entry_signals": values["biased_entry_signals"],
                   "biased_exit_signals": values["biased_exit_signals"],
                   "biased_indicators": [s.strip() for s in (row["biased_indicators"] or "").split(",") if s.strip()]},
    }


def _recursive_result(raw: bytes, filename: str, options: dict[str, Any]) -> dict[str, Any]:
    """Capture indicators and checked candles actually logged by the native analyzer."""
    log = raw.decode("utf-8", errors="replace")
    started = re.search(r"Recursive test of " + re.escape(filename) + r" started\.", log) is not None
    ended = (re.search(r"Checking recursive and indicator-only lookahead bias of indicators of "
                       + re.escape(filename) + r" took \d+ seconds\.", log) is not None)
    candles = sorted({int(value) for value in re.findall(r"Calculating indicators using startup candle of (\d+)\.", log)})
    pair = re.findall(r"Using pair ([^\r\n]+?) only for recursive analysis\. Replacing whitelist\.", log)
    indicators = sorted(set(re.findall(r"=> found lookahead in indicator ([^\r\n]+)", log)))
    no_lookahead = "No lookahead bias on indicators found." in log
    if not started or not ended or not candles or (not indicators and not no_lookahead):
        raise ValidationError("Native recursive analysis lacks completion and indicator coverage")
    requested = options.get("startup_candle")
    coverage = "evaluated" if pair and (requested is None or set(requested) <= set(candles)) else "partial"
    return {
        "coverage": {"status": coverage, "startup_candles_checked": candles,
                     "requested_startup_candles": requested,
                     "pair_checked": pair[-1] if pair else None},
        "result": {"indicator_lookahead": "detected" if indicators else "none_detected",
                   "lookahead_indicators": indicators,
                   "recursive_variance_table_present": "Recursive Analysis" in log},
    }


def collect_backtest(work: Path, job_id: str, input_sha256: str) -> NativeOutcome | None:
    """Return only a matching terminal job; verify every stored artifact byte."""
    out = work / "out"
    terminal_path = out / "terminal.json"
    if not terminal_path.is_file():
        return None
    if terminal_path.resolve(strict=True) != terminal_path:
        raise ValidationError("Native receipt must be inside the execution directory.")
    raw_terminal = _read_artifact(terminal_path, 2**20)
    terminal = parse_json(raw_terminal)
    request = _request(work)
    if (not isinstance(terminal, dict) or terminal.get("schema_version") != 1
            or terminal.get("job_id") != job_id or terminal.get("input_sha256") != input_sha256
            or request.get("job_id") != job_id or request.get("input_sha256") != input_sha256
            or type(terminal.get("exit_code")) is not int
            or (terminal["exit_code"] == 0 and (terminal.get("native_exit_code") != 0
                                                or not isinstance(terminal.get("freqtrade_version"), str)))
            or terminal.get("state") != ("succeeded" if terminal["exit_code"] == 0 else "failed")):
        raise ValidationError("Native receipt does not match the frozen job and exit state.")
    files = {"result/terminal.json": raw_terminal}
    expected = terminal.get("artifacts")
    if not isinstance(expected, dict) or _artifact_hashes(out) != expected or "freqtrade.log" not in expected:
        raise ValidationError("Native artifacts do not match the terminal SHA-256 manifest.")
    remaining = MAX_BUNDLE_BYTES - len(raw_terminal)
    for name, sha in expected.items():
        path = out / name
        hyperopt = (terminal["exit_code"] == 0 and request["spec"]["execution"]["kind"] == "hyperopt"
                    and terminal.get("kind") == "hyperopt" and "/" not in name and name.endswith(".fthypt"))
        raw = _read_artifact(path, remaining, expected_sha256=sha, hyperopt=hyperopt)
        remaining -= len(raw)
        files[f"result/{name}"] = raw
    metadata = {key: terminal.get(key) for key in (
        "exit_code", "native_exit_code", "error", "freqtrade_version", "started_at", "ended_at",
    )}
    spec = request["spec"]
    kind = spec["execution"]["kind"]
    if kind != "backtest":
        if (terminal.get("kind") != kind or (terminal["exit_code"] == 0
                                               and terminal.get("freqtrade_version") != "2026.10")):
            raise ValidationError("Native receipt kind or engine version does not match the frozen job")
        options = _staged_inputs(work, spec)["options"]
        metadata.update({"kind": kind, "frozen_options": options})
    if terminal["exit_code"] != 0:
        return NativeOutcome(False, metadata, files)
    if kind != "backtest":
        try:
            label = spec["candidate"]["entrypoint"]
            source = next(item["path"] for item in spec["inputs"] if item["role"] == "strategy")
            if kind == "hyperopt":
                index = parse_json(files["result/.last_result.json"])
                name = index["latest_hyperopt"]
                if (not isinstance(name, str) or PurePosixPath(name).name != name
                        or not name.endswith(".fthypt") or "\\" in name
                        or {p for p in expected if p.endswith(".fthypt")} != {name}):
                    raise ValidationError("Native Hyperopt result index is inconsistent")
                log_evidence = _hyperopt_execution(files["result/freqtrade.log"])
                received = terminal["native_execution"]
                if any(value != log_evidence[key] for key, value in received.items() if value is not None):
                    raise ValidationError("Native Hyperopt terminal measurements differ from the original log.")
                argv = parse_json(files["result/launch.json"])["argv"]
                userdir = argv[argv.index("--userdir") + 1].replace("\\", "/")
                logged_path = log_evidence["logged_result_path"]
                if not isinstance(logged_path, str) or logged_path.replace("\\", "/") != f"{userdir}/hyperopt_results/{name}":
                    raise ValidationError("Native Hyperopt log points to a different result archive.")
                result = _hyperopt_result(files[f"result/{name}"], options, log_evidence)
                archive = f"result/{name}"
            elif kind == "lookahead":
                result = _lookahead_result(files["result/lookahead.csv"], label,
                                           PurePosixPath(source).name, options)
                archive = "result/lookahead.csv"
            else:
                result = _recursive_result(files["result/freqtrade.log"], PurePosixPath(source).name,
                                           options)
                archive = "result/freqtrade.log"
        except (KeyError, TypeError, ValueError, StopIteration) as exc:
            return NativeOutcome(False, {**metadata, "error": "invalid_native_result",
                                         "failure_stage": kind, "failure_type": type(exc).__name__}, files)
        return NativeOutcome(True, {**metadata, "strategy": label, **result, "result_archive": archive}, files)
    try:
        report_index = parse_json(files["result/.last_result.json"])
        zip_name = report_index["latest_backtest"]
        if (not isinstance(zip_name, str) or PurePosixPath(zip_name).name != zip_name or not zip_name.endswith(".zip")
                or {name for name in expected if name.lower().endswith(".zip")} != {zip_name}):
            raise ValidationError("Expected one ZIP identified by the native result index.")
        label = spec["candidate"]["entrypoint"]
        strategy = next(item for item in spec["inputs"] if item["role"] == "strategy")
        location = f"result/{zip_name}"
        stats = result_statistics(files[location], zip_name, label, strategy["sha256"])
    except (KeyError, TypeError, StopIteration, ValidationError) as exc:
        return NativeOutcome(False, {**metadata, "error": "invalid_native_result",
                                     "failure_stage": kind, "failure_type": type(exc).__name__}, files)
    return NativeOutcome(True, {**metadata, "strategy": label, "statistics": stats, "result_archive": location}, files)


if __name__ == "__main__" and "--worker" in sys.argv[1:]:
    from .process_scope import protect_tree

    directory = Path.cwd()
    protect_tree(f'native-{_request(directory)["job_id"]}')
    _run_worker(directory)
