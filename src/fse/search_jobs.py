"""Bind a frozen indicator search to FSE job inputs and native archive evidence."""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from decimal import Decimal
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Any

from .archive import MAX_ARTIFACT_BYTES
from .search import SearchError, _checked_frozen, grid_points, reconcile_search
from .spec import ValidationError, digest, encode_json, exact_object, parse_json
from .store import Store

MAX_SEARCH_BYTES = 8 * 1024 * 1024


def file_hashes(root: Path, paths: Any) -> dict[str, str]:
    if not isinstance(paths, dict) or not paths:
        raise ValidationError("Search inputs must name project-relative files.")
    result = {}
    for key, name in paths.items():
        if (
            not isinstance(name, str) or "\\" in name or ":" in name
            or any(part in {"", ".", ".."} for part in name.split("/"))
        ):
            raise ValidationError("Search inputs must use project-relative slash-separated paths.")
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file() or path.relative_to(root).parts[0] in {".git", ".fse"}:
            raise ValidationError("Search inputs must be regular files within the project.")
        with path.open("rb") as stream:
            result[key] = hashlib.file_digest(stream, "sha256").hexdigest()
    return result


def _parameters(mapping: dict[str, dict[str, str]], parameters: dict[str, Any], *, native: bool) -> dict[str, Any]:
    point: dict[str, Any] = {}
    for slot, members in mapping.items():
        values = {}
        for label, path in members.items():
            value: Any = parameters
            parts = path.split(".")
            for part in (parts[-1:] if native else parts):
                if not isinstance(value, dict) or part not in value:
                    raise ValidationError(f"Native parameters lack the search binding {path}.")
                value = value[part]
            values[label] = value
        point[slot] = values
    return point


def _binding(spec: dict[str, Any], raw: bytes) -> tuple[dict[str, Any], dict[str, Any]]:
    if len(raw) > MAX_SEARCH_BYTES:
        raise ValidationError("Native search binding exceeds 8 MiB.")
    binding = exact_object(parse_json(raw), "schema_version", "frozen", "run_key", "input_paths", "parameter_map")
    if type(binding["schema_version"]) is not int or binding["schema_version"] != 1:
        raise ValidationError("Unsupported native search binding schema_version.")
    try:
        frozen, _ = _checked_frozen(binding["frozen"])
        key = binding["run_key"]
        if not isinstance(key, str) or key not in frozen["plan"]["runs"]:
            raise SearchError("The native binding refers to an unplanned run.")
    except (KeyError, TypeError, SearchError) as exc:
        raise ValidationError(str(exc)) from None
    run = frozen["plan"]["runs"][key]
    paths = binding["input_paths"]
    hashes = {item["path"]: item["sha256"] for item in spec["inputs"]}
    if (
        not isinstance(paths, dict) or paths.keys() != frozen["input_hashes"].keys()
        or any(not isinstance(path, str) or hashes.get(path) != frozen["input_hashes"][name] for name, path in paths.items())
    ):
        raise ValidationError("Native search inputs do not match the frozen input hashes.")
    mapping = binding["parameter_map"]
    atoms = run["structure"]["atoms"]
    if not isinstance(mapping, dict) or mapping.keys() != atoms.keys():
        raise ValidationError("Bind the native parameters for each active indicator slot.")
    for slot, members in mapping.items():
        atom = atoms[slot]
        names = atom["points"][0].keys() if "points" in atom else atom["domains"].keys()
        if (
            not isinstance(members, dict) or members.keys() != names
            or any(not isinstance(path, str) or any(not part.isidentifier() for part in path.split(".")) for path in members.values())
        ):
            raise ValidationError("Search parameter bindings must name each native parameter.")
    execution = spec["execution"]
    options = execution["options"]
    timerange = run.get("timerange")
    if timerange is not None and options.get("timerange") != timerange:
        raise ValidationError("The native timerange differs from the frozen training fold.")
    if execution["kind"] == "hyperopt":
        settings = run.get("hyperopt")
        inventory = frozen["plan"]["inventory"]["runs"][key]
        remaining = run["hyperopt_epochs"] - inventory["verified_hyperopt_epochs"] - inventory["inflight_hyperopt_epochs"]
        if not settings or remaining < settings["startup_trials"] + settings.get("minimum_feedback_batches", 1) * settings["workers"] or any(
            options.get(option, default) != expected
            for option, default, expected in (
                ("epochs", None, remaining),
                ("job_workers", None, settings["workers"]), ("random_state", None, run["seed"]),
                ("hyperopt_loss", None, settings["loss"]), ("freqtrade_version", "2026.10", settings["freqtrade_version"]),
            )
        ):
            raise ValidationError("Native Hyperopt options differ from the frozen run budget or settings.")
        if settings.get("spaces") is not None and options.get("spaces") != settings["spaces"]:
            raise ValidationError("Native Hyperopt spaces differ from the frozen run.")
    else:
        if execution["kind"] != "backtest":
            raise ValidationError("An ordinary grid point needs a native backtest.")
        point = _parameters(mapping, spec["candidate"]["parameters"], native=False)
        try:
            if not any(point == entry["parameters"] for entry in grid_points(binding["frozen"], key)):
                raise ValidationError("The native backtest parameters are outside the remaining frozen grid.")
        except SearchError as exc:
            raise ValidationError(str(exc)) from None
    return binding, run


def validate_search_input(spec: dict[str, Any], raw: bytes) -> None:
    _binding(spec, raw)


def _trade_path(metrics: Any) -> str | None:
    if not isinstance(metrics, dict) or not isinstance(metrics.get("trades"), list):
        return None
    trades = metrics["trades"]
    if metrics.get("total_trades") != len(trades) or any(
        not isinstance(row, dict) or not {"pair", "open_timestamp", "close_timestamp"} <= row.keys()
        for row in trades
    ):
        return None
    # Compare executions without strategy-specific tags or profit labels.
    fields = ("pair", "open_timestamp", "close_timestamp", "is_short", "open_rate", "close_rate", "amount", "orders")
    return digest(encode_json(sorted(encode_json({key: row.get(key) for key in fields}) for row in trades)))


def _backtest_metrics(raw: bytes, path: str, strategy: str) -> dict[str, Any]:
    stem = PurePosixPath(path).stem
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            item = archive.getinfo(f"{stem}.json")
            if item.file_size > MAX_ARTIFACT_BYTES:
                raise ValidationError("Backtest report exceeds the native artifact limit.")
            report = json.loads(archive.read(item), parse_float=Decimal, parse_constant=lambda _: None)
            return report["strategy"][strategy]
    except (KeyError, ValueError, UnicodeError, zipfile.BadZipFile) as exc:
        raise ValidationError("The native archive lacks its expected backtest report.") from exc


def _native_counts(binding: dict[str, Any], run: dict[str, Any], spec: dict[str, Any],
                   native: dict[str, Any], files: dict[str, bytes]) -> dict[str, Any]:
    path = native["result_archive"]
    mapping = binding["parameter_map"]
    if spec["execution"]["kind"] == "backtest":
        point = _parameters(mapping, spec["candidate"]["parameters"], native=False)
        trading_path = _trade_path(_backtest_metrics(files[path], path, native["strategy"]))
        return {"ordinary_backtests_completed": 1, "parameters": [point],
                "trade_path_hashes": [trading_path] if trading_path is not None else []}
    params, paths = [], []
    for line in BytesIO(files[path]):
        epoch = json.loads(line, parse_float=Decimal, parse_constant=lambda _: None)
        params.append(_parameters(mapping, epoch["params_dict"], native=True))
        trading_path = _trade_path(epoch.get("results_metrics"))
        if trading_path is not None:
            paths.append(trading_path)
        if "is_initial_point" in epoch and epoch["is_initial_point"] is not (epoch["current_epoch"] <= run["hyperopt"]["startup_trials"]):
            raise ValidationError("Native Hyperopt startup epochs differ from the frozen budget.")
    coverage = native["coverage"]
    if len(params) != coverage["saved_epochs"]:
        raise ValidationError("The native epoch count differs from the verified receipt.")
    log = files.get("result/freqtrade.log", b"").decode("utf-8", errors="replace")
    observed = re.search(r"Using optuna sampler ([^ (.]+)", log)
    if observed and observed.group(1).rstrip(".") != run["hyperopt"]["sampler"]:
        raise ValidationError("Native Hyperopt sampler differs from the frozen settings.")
    return {"epochs_completed": len(params), "parameters": params, "trade_path_hashes": paths}


def reconcile_jobs(store: Store, frozen: dict[str, Any], job_ids: Any) -> dict[str, Any]:
    manifest, manifest_sha = _checked_frozen(frozen)
    if not isinstance(job_ids, list) or not all(isinstance(item, str) for item in job_ids):
        raise ValidationError("Search job references must be a list of FSE job IDs.")
    receipts = []
    for job_id in dict.fromkeys(job_ids):
        job = store.job(job_id, include_spec=True)
        spec, state = job["spec"], job["state"]
        declared = [item["path"] for item in spec["inputs"] if item["role"] == "search"]
        if len(declared) != 1:
            raise ValidationError("Search jobs need one frozen search binding.")
        files = {record["path"]: data for record, data in store.evidence(job_id)}
        raw = files.get(f"inputs/{declared[0]}")
        if raw is None:
            if state == "prepared":
                raise ValidationError("The prepared job has no archived search binding. Submit it before reconciliation.")
            raise ValidationError("The archived job is missing its frozen search binding.")
        binding, run = _binding(spec, raw)
        if binding["frozen"]["manifest_sha256"] != manifest_sha:
            raise ValidationError("The native job belongs to another search manifest.")
        method = "hyperopt" if spec["execution"]["kind"] == "hyperopt" else "ordinary_grid"
        receipt = {"run_key": binding["run_key"], "native_job_id": job_id, "admitted": state != "prepared", "method": method,
                   "state": {"prepared": "pending", "queued": "pending", "claimed": "running"}.get(state, state),
                   "input_hashes": manifest["input_hashes"]}
        if state in {"prepared", "queued", "claimed"}:
            receipt["reserved_evaluations"] = spec["execution"]["options"]["epochs"] if method == "hyperopt" else 1
        if state in {"completed", "failed"}:
            result = store.result(job_id)
            if result["input_sha256"] != job["input_sha256"] or result["state"] != state:
                raise ValidationError("The native result does not match the frozen search job.")
            native = result["native"]
            if state == "completed":
                if result.get("validated") is not True:
                    raise ValidationError("The search job lacks a validated native result.")
                receipt.update(_native_counts(binding, run, spec, native, files),
                               evidence_verified=True, evidence_scope="training")
            else:
                receipt["reason"] = native.get("error") or "native execution failed"
        receipts.append(receipt)
    return reconcile_search(frozen, receipts)
