"""Pure planning, freezing, and receipt reconciliation for bounded indicator searches.

The module deliberately performs no persistence or execution. A trusted host owns
the returned manifest digest and uses the frozen run keys when admitting work.
"""
from __future__ import annotations

import hashlib
import itertools
import math
import re
from bisect import bisect_right
from decimal import Decimal
from functools import wraps
from typing import Any, Callable, Iterable, Mapping, TypeVar

from .spec import ValidationError, encode_json

SPEC_SCHEMA = "fse-indicator-search/1"
FREEZE_SCHEMA = "fse-indicator-search-freeze/1"
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_FORMS = {"lt", "le", "gt", "ge", "interval", "outside", "cross_up", "cross_down",
          "sustained_lt", "sustained_gt"}
_INTERVALS = {"interval", "outside"}
Numeric = int | float | Decimal
T = TypeVar("T")


class SearchError(ValueError):
    """Invalid, inconsistent, or insufficiently evidenced search data."""


def canonical_json(value: Any) -> bytes:
    try:
        return encode_json(value).encode("ascii")
    except (TypeError, ValueError, UnicodeError, ValidationError, RecursionError) as exc:
        raise SearchError("value is not canonical JSON") from exc


def sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _fields(value: Any, required: Iterable[str], optional: Iterable[str] = ()) -> None:
    if type(value) is not dict or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise SearchError("missing or unknown fields")


def _identifier(value: Any, label: str = "identity") -> str:
    if type(value) is not str or not _IDENTIFIER.fullmatch(value):
        raise SearchError(f"invalid {label}")
    return value


def _integer(value: Any, minimum: int = 0) -> int:
    if type(value) is Decimal and value.is_finite() and value == value.to_integral_value():
        value = int(value)
    if type(value) is not int or value < minimum:
        raise SearchError("invalid integer")
    return value


def _guard_shapes(function):
    """Normalize malformed nested JSON shapes to the public validation error."""
    @wraps(function)
    def checked(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except SearchError:
            raise
        except (TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
            raise SearchError("malformed search data") from exc
    return checked


def _rationale(value: Any) -> str:
    if type(value) is not str or not value.strip():
        raise SearchError("nonempty rationale required")
    return value.strip()


def _connective(value: Any) -> str:
    if type(value) is not str or value not in {"AND", "OR"}:
        raise SearchError("invalid connective")
    return value


def _unique(values: Any, converter: Callable[[Any], T]) -> list[T]:
    if type(values) is not list or not values:
        raise SearchError("finite nonempty choices required")
    result = [converter(x) for x in values]
    if len(set(result)) != len(result):
        raise SearchError("duplicate choices")
    return result


def _number(value: Any) -> Numeric:
    if type(value) is Decimal:
        if not value.is_finite():
            raise SearchError("finite numeric choice required")
        return int(value) if value == value.to_integral_value() else value
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        raise SearchError("finite numeric choice required")
    return int(value) if type(value) is float and value.is_integer() else value


def _axis(values: Any) -> list[Numeric]:
    if type(values) is not list or not values:
        raise SearchError("finite nonempty parameter domain required")
    normalized = [_number(value) for value in values]
    return sorted(set(normalized))


def _atom(value: Any) -> dict:
    if type(value) is not dict or value.get("form") not in _FORMS:
        raise SearchError("invalid indicator form")
    form = value["form"]
    space = "points" if "points" in value else "domains"
    _fields(value, ("indicator", "timeframe", "form", space), ("endpoints",) if form in _INTERVALS else ())
    _identifier(value["indicator"], "indicator")
    if type(value["timeframe"]) is not str or not re.fullmatch(r"[1-9][0-9]*[smhdwMy]", value["timeframe"]):
        raise SearchError("invalid timeframe")
    point_rows: list[dict[str, Numeric]] | None = None
    domains: dict[str, list[Numeric]] | None = None
    if space == "points":
        rows = value[space]
        if type(rows) is not list or not rows or type(rows[0]) is not dict or not rows[0]:
            raise SearchError("explicit finite points required")
        names = sorted(_identifier(k, "parameter") for k in rows[0])
        by_key: dict[bytes, dict[str, Numeric]] = {}
        for row in rows:
            _fields(row, names)
            point = {name: _number(row[name]) for name in names}
            by_key[canonical_json(point)] = point
        point_rows = [by_key[key] for key in sorted(by_key)]
        if form in _INTERVALS and any(p.get("lower", 0) >= p.get("upper", 0) for p in point_rows):
            raise SearchError("interval lower bound must be below upper bound")
    else:
        raw = value[space]
        if type(raw) is not dict or not raw:
            raise SearchError("finite parameter domains required")
        domains = {_identifier(k, "parameter"): _axis(v) for k, v in sorted(raw.items())}
    available_axes: set[str] = set(point_rows[0]) if point_rows is not None else set(domains or {})
    if "period" in available_axes:
        periods = ([p["period"] for p in point_rows] if point_rows is not None
                   else (domains or {})["period"])
        if any(type(p) is not int or p < 1 for p in periods):
            raise SearchError("periods must be positive integers")
    if form in _INTERVALS:
        endpoints = value.get("endpoints")
        if type(endpoints) is not list or len(endpoints) != 2 or any(type(x) is not bool for x in endpoints):
            raise SearchError("interval endpoint convention required")
        if not {"lower", "upper"} <= available_axes:
            raise SearchError("interval requires lower and upper domains")
    elif not available_axes or {"lower", "upper"} & available_axes:
        raise SearchError("invalid parameter domains")
    parameters: list[dict[str, Numeric]] | dict[str, list[Numeric]]
    parameters = point_rows if point_rows is not None else domains or {}
    atom = {**value, space: parameters}
    if _point_count(atom) < 1:
        raise SearchError("no legal parameter points")
    return atom


def _point_count(atom: dict) -> int:
    if "points" in atom:
        return len(atom["points"])
    domains = atom["domains"]
    if atom["form"] not in _INTERVALS:
        return math.prod(len(axis) for axis in domains.values())
    ups = domains["upper"]
    return sum(len(ups) - bisect_right(ups, low) for low in domains["lower"]) * math.prod(
        len(axis) for key, axis in domains.items() if key not in {"lower", "upper"})


def _atom_points(atom: dict):
    if "points" in atom:
        yield from atom["points"]
    elif atom["form"] not in _INTERVALS:
        names = tuple(atom["domains"])
        for row in itertools.product(*(atom["domains"][name] for name in names)):
            yield dict(zip(names, row, strict=True))
    else:
        domains = atom["domains"]
        names = tuple(k for k in domains if k not in {"lower", "upper"})
        for low in domains["lower"]:
            for high in domains["upper"][bisect_right(domains["upper"], low):]:
                for row in itertools.product(*(domains[name] for name in names)):
                    yield {**dict(zip(names, row, strict=True)), "lower": low, "upper": high}


def _catalog(
    slots: Any, connectives: list[str], constraints: Any,
) -> tuple[dict[str, dict[str, Any]], dict[tuple[str, tuple[tuple[str, str], ...]], str]]:
    if type(slots) is not dict or not slots:
        raise SearchError("indicator slots required")
    normalized: dict[str, dict[str, Any]] = {}
    for slot_name, slot in sorted(slots.items()):
        _identifier(slot_name, "slot")
        _fields(slot, ("optional", "options"))
        if type(slot["optional"]) is not bool or type(slot["options"]) is not dict or not slot["options"]:
            raise SearchError("each slot needs finite options and optional boolean")
        normalized[slot_name] = {"optional": slot["optional"], "options": {
            _identifier(name, "choice"): _atom(atom) for name, atom in sorted(slot["options"].items())}}
    _fields(constraints, (), ("requires", "excludes"))
    raw_requires, raw_excludes = constraints.get("requires", []), constraints.get("excludes", [])
    if type(raw_requires) is not list or type(raw_excludes) is not list:
        raise SearchError("constraints requires and excludes must be lists")

    def choice_ref(ref):
        _fields(ref, ("slot", "choice"))
        slot, choice = _identifier(ref["slot"], "slot"), _identifier(ref["choice"], "choice")
        if slot not in normalized or choice not in normalized[slot]["options"]:
            raise SearchError("constraint references an unregistered choice")
        return slot, choice

    required_pairs: list[tuple[tuple[str, str], tuple[str, str]]] = [
        (choice_ref(x["if"]), choice_ref(x["then"])) for x in raw_requires
    ]
    excluded_pairs: list[tuple[tuple[str, str], tuple[str, str]]] = [
        (choice_ref(x["left"]), choice_ref(x["right"])) for x in raw_excludes
    ]
    axes: list[list[tuple[str | None, dict[str, Any] | None]]] = []
    for slot, definition in normalized.items():
        slot_choices: list[tuple[str | None, dict[str, Any] | None]] = [
            (name, atom) for name, atom in definition["options"].items()
        ]
        if definition["optional"]:
            slot_choices.insert(0, (None, None))
        axes.append(slot_choices)
    structures: dict[str, dict[str, Any]] = {}
    selected_lookup: dict[tuple[str, tuple[tuple[str, str], ...]], str] = {}
    for selection in itertools.product(*axes):
        selected_choices: dict[str, str] = {
            name: option for name, (option, _) in zip(normalized, selection, strict=True) if option is not None
        }
        if not selected_choices:
            continue
        selected_pairs = {(slot, choice) for slot, choice in selected_choices.items()}
        if (any(a in selected_pairs and b not in selected_pairs for a, b in required_pairs) or
                any(a in selected_pairs and b in selected_pairs for a, b in excluded_pairs)):
            continue
        atoms: dict[str, dict[str, Any]] = {}
        for slot, (choice, atom) in zip(normalized, selection, strict=True):
            if choice is not None:
                assert atom is not None
                atoms[slot] = atom
        encoded_atoms = [canonical_json(atom) for atom in atoms.values()]
        if len(set(encoded_atoms)) != len(encoded_atoms):
            continue
        for connective in ("AND",) if len(atoms) == 1 else connectives:
            identity = "rule_" + sha256(canonical_json([connective, sorted(x.decode() for x in encoded_atoms)]))[:32]
            structures.setdefault(identity, {"id": identity, "choices": selected_choices, "combine": connective,
                "atoms": atoms, "parameter_points": math.prod(_point_count(a) for a in atoms.values())})
            selected_lookup[(connective, tuple(sorted(selected_choices.items())))] = identity
    if not structures:
        raise SearchError("constraints leave no valid structures")
    return structures, selected_lookup


def _parameter_points(structure: dict):
    slots = tuple(structure["atoms"])
    axes = [_atom_points(structure["atoms"][slot]) for slot in slots]
    for selected in itertools.product(*axes):
        yield {slot: dict(point) for slot, point in zip(slots, selected, strict=True)}


def _normalize_point(point: Any, structure: dict) -> dict:
    if type(point) is not dict or set(point) != set(structure["atoms"]):
        raise SearchError("normalized parameter point must contain exactly the active slots")
    normalized = {}
    for slot, atom in structure["atoms"].items():
        parameters = point[slot]
        if type(parameters) is not dict:
            raise SearchError("normalized slot parameters must be objects")
        names = set(atom["points"][0]) if "points" in atom else set(atom["domains"])
        if set(parameters) != names:
            raise SearchError("normalized parameters do not match the registered indicator")
        value = {name: _number(parameters[name]) for name in sorted(parameters)}
        if "points" in atom:
            if canonical_json(value) not in {canonical_json(candidate) for candidate in atom["points"]}:
                raise SearchError("parameter point is outside the registered explicit points")
        else:
            domains = atom["domains"]
            if any(value[name] not in domains[name] for name in value):
                raise SearchError("parameter value is outside its registered axis")
            if atom["form"] in _INTERVALS and value["lower"] >= value["upper"]:
                raise SearchError("interval lower bound must be below upper bound")
        normalized[slot] = value
    return normalized


def _grid_entry(run_key: str, parameters: dict) -> dict:
    return {"run_key": run_key, "point_id": sha256(canonical_json(parameters)), "parameters": parameters}


def _checked_run(frozen: Mapping[str, Any], run_key: str) -> tuple[dict, dict, dict]:
    manifest, _ = _checked_frozen(frozen)
    plan = manifest["plan"]
    if type(run_key) is not str or run_key not in plan.get("runs", {}):
        raise SearchError("unknown frozen run key")
    return manifest, plan, plan["runs"][run_key]


@_guard_shapes
def grid_points(frozen: Mapping[str, Any], run_key: str) -> list[dict]:
    """Return pending deterministic points, normalized for one ordinary backtest each."""
    _, plan, run = _checked_run(frozen, run_key)
    if not run["ordinary_backtests"]:
        raise SearchError("grid_points requires an ordinary-grid run")
    inventory = plan.get("inventory", {}).get("runs", {}).get(run_key, {})
    covered = inventory.get("covered_points", {})
    remaining = run["ordinary_backtests"] - inventory.get("verified_ordinary_backtests", 0) - \
        inventory.get("inflight_ordinary_backtests", 0)
    if remaining <= 0:
        return []
    points = []
    for point in _parameter_points(run["structure"]):
        entry = _grid_entry(run_key, point)
        if entry["point_id"] in covered:
            continue
        points.append(entry)
        if len(points) == remaining:
            break
    return points


def _evidence_status(spec: dict) -> dict:
    evidence = spec.get("evidence")
    if type(evidence) is not dict:
        return {"status": "insufficient", "reason": "training evidence not supplied"}
    try:
        _fields(evidence, ("positive_examples", "negative_examples", "training_only", "input_hashes"),
                ("references",))
        pos, neg = _integer(evidence["positive_examples"], 0), _integer(evidence["negative_examples"], 0)
        hashes = _input_hashes(evidence["input_hashes"])
        if evidence["training_only"] is not True:
            return {"status": "blocked", "reason": "evidence must be training-only"}
        if not pos or not neg:
            return {"status": "insufficient", "reason": "both positive and negative training examples are required"}
        references = evidence.get("references", [])
        if type(references) is not list:
            raise SearchError("evidence references must be a list")
        required_roles = {"baseline_source", "effective_parameters", "positive_trade", "negative_trade"}
        seen_roles = set()
        folds = spec.get("folds", [])
        for reference in references:
            _fields(reference, ("role", "sha256", "reference", "fold"), ("decision_visible",))
            role = reference["role"]
            if role not in required_roles:
                raise SearchError("unsupported evidence reference role")
            if type(reference["sha256"]) is not str or reference["sha256"] not in hashes.values():
                raise SearchError("evidence reference SHA-256 is not bound to a frozen input")
            _rationale(reference["reference"])
            fold = _identifier(reference["fold"], "evidence fold")
            if fold not in folds or re.search(r"holdout|test|validation", fold, re.I):
                raise SearchError("evidence reference must identify a training fold")
            if "decision_visible" in reference and type(reference["decision_visible"]) is not bool:
                raise SearchError("decision_visible must be boolean")
            seen_roles.add(role)
        gaps = [f"missing structured {role} reference" for role in sorted(required_roles - seen_roles)]
        return {"status": "sufficient", "positive_examples": pos, "negative_examples": neg,
                "input_hashes": hashes, "references": references, "evidence_gaps": gaps}
    except SearchError as exc:
        return {"status": "insufficient", "reason": str(exc)}


def _input_hashes(value: Any) -> dict[str, str]:
    if type(value) is not dict or not value:
        raise SearchError("input hashes required")
    result = {}
    for key, digest in sorted(value.items()):
        _identifier(key, "input identity")
        if type(digest) is not str or not _DIGEST.fullmatch(digest):
            raise SearchError("input hash must be lowercase SHA-256")
        result[key] = digest
    return result


def _plan_search(spec: Mapping[str, Any]) -> dict:
    """Enumerate valid structures and count their legal points and planned budgets."""
    if not isinstance(spec, Mapping):
        raise SearchError("search spec must be an object")
    spec = dict(spec)
    _fields(spec, ("schema", "slots", "connectives", "folds", "seeds", "coverage", "rationale", "runs"),
            ("constraints", "evidence", "validation", "omissions", "budget", "inventory", "fold_windows"))
    if spec["schema"] != SPEC_SCHEMA or spec["coverage"] not in {"all", "selected"}:
        raise SearchError("unsupported schema or coverage mode")
    rationale = _rationale(spec["rationale"])
    connectives = _unique(spec["connectives"], _connective)
    constraints = spec.get("constraints", {})
    structures, lookup = _catalog(spec["slots"], connectives, constraints)
    folds = _unique(spec["folds"], lambda x: _identifier(x, "fold"))
    seeds = _unique(spec["seeds"], lambda x: _integer(x, 1))
    fold_windows = spec.get("fold_windows", {})
    if type(fold_windows) is not dict or set(fold_windows) - set(folds):
        raise SearchError("fold_windows must map registered folds to timeranges")
    for timerange in fold_windows.values():
        _rationale(timerange)
    if any(re.search(r"holdout|test|validation", fold, re.I) for fold in folds):
        raise SearchError("search planning cannot use validation or holdout folds")
    if type(spec["runs"]) is not list:
        raise SearchError("runs must be a list")
    runs = {}
    for run in spec["runs"]:
        _fields(run, ("choices", "combine", "fold", "seed", "rationale"),
                ("epochs", "budget", "hyperopt", "admission", "allocation"))
        if type(run["choices"]) is not dict or not run["choices"]:
            raise SearchError("run choices required")
        choices = tuple(sorted((_identifier(k, "slot"), _identifier(v, "choice")) for k, v in run["choices"].items()))
        fold, seed = _identifier(run["fold"], "fold"), _integer(run["seed"], 1)
        if fold not in folds or seed not in seeds:
            raise SearchError("unregistered fold or seed")
        run_connective = _connective(run["combine"])
        structure_id = lookup.get((run_connective, choices))
        if structure_id is None:
            raise SearchError("run selects an invalid structure")
        key = f"{structure_id}:{fold}:{seed}"
        if key in runs:
            raise SearchError("duplicate structure/fold/seed budget")
        structure = structures[structure_id]
        if "budget" in run:
            run_budget = run["budget"]
            _fields(run_budget, (), ("ordinary_backtests", "hyperopt_epochs"))
            ordinary_budget = _integer(run_budget.get("ordinary_backtests", 0), 0)
            epochs = _integer(run_budget.get("hyperopt_epochs", 0), 0)
            if "epochs" in run:
                raise SearchError("use either legacy epochs or per-run budget, not both")
            if ordinary_budget + epochs == 0:
                raise SearchError("per-run budget must allocate ordinary backtests or Hyperopt epochs")
        else:
            epochs = _integer(run.get("epochs", 0), 0)
            ordinary_budget = structure["parameter_points"] if epochs == 0 else 0
        if ordinary_budget > structure["parameter_points"] or epochs > structure["parameter_points"]:
            raise SearchError("Hyperopt epochs exceed legal parameter points")
        method = ("mixed" if ordinary_budget and epochs else "ordinary_grid" if ordinary_budget
                  else "hyperopt")
        hyperopt = run.get("hyperopt")
        if epochs:
            if type(hyperopt) is not dict:
                raise SearchError("Hyperopt run must freeze sampler, loss, version, seed, workers, startup and stop rule")
            _fields(hyperopt, ("freqtrade_version", "sampler", "loss", "seed", "startup_trials", "workers", "stopping_rule"),
                    ("minimum_feedback_batches", "spaces"))
            for name in ("freqtrade_version", "sampler", "loss", "stopping_rule"):
                _rationale(hyperopt[name])
            if _integer(hyperopt["seed"], 0) != seed or _integer(hyperopt["workers"], 1) < 1:
                raise SearchError("Hyperopt seed/workers do not match run")
            startup = _integer(hyperopt["startup_trials"], 0)
            minimum_feedback = _integer(hyperopt.get("minimum_feedback_batches", 1), 1)
            if startup + minimum_feedback * hyperopt["workers"] > epochs:
                raise SearchError("Hyperopt budget does not fit its minimum completed feedback batches")
            if "spaces" in hyperopt:
                spaces = _unique(hyperopt["spaces"], _rationale)
                hyperopt = {**hyperopt, "spaces": spaces}
        elif hyperopt is not None:
            raise SearchError("grid run cannot declare Hyperopt settings")
        allocation = {}
        if "allocation" in run:
            limits = run["allocation"]
            names = ("minimum", "maximum", "effective_points", "uncovered_paths", "authorized", "time_capacity")
            _fields(limits, names)
            minimum, maximum, effective, paths, authorized, capacity = (_integer(limits[k], 1) for k in names)
            if effective > structure["parameter_points"] or paths > effective:
                raise SearchError("allocation exceeds the effective search space")
            bounds = dict(maximum=maximum, effective_points=effective, coverage=max(minimum, paths),
                          authorized=authorized, time_capacity=capacity)
            selected = min(bounds.values())
            if selected < minimum or epochs != selected:
                raise SearchError("epoch request differs from allocation or is below the declared minimum")
            allocation["allocation"] = {**limits, "selected": selected,
                                        "limited_by": [k for k, v in bounds.items() if v == selected]}
        admission = run.get("admission", {"status": "planned"})
        if type(admission) is not dict or admission.get("status") not in {"planned", "admitted", "not_run"}:
            raise SearchError("invalid run admission status")
        if admission["status"] == "not_run" and not isinstance(admission.get("reason"), str):
            raise SearchError("not_run requires a reason")
        planned_feedback = ((epochs - hyperopt["startup_trials"]) // hyperopt["workers"] if epochs else 0)
        runs[key] = {**allocation, "key": key, "structure": structure, "fold": fold, "seed": seed, "epochs": epochs,
                     "ordinary_backtests": ordinary_budget, "hyperopt_epochs": epochs,
                     "method": method, "rationale": _rationale(run["rationale"]), "hyperopt": hyperopt,
                     "planned_feedback_batches": planned_feedback, "admission": admission,
                     **({"timerange": fold_windows[fold]} if fold in fold_windows else {})}
    possible = len(structures) * len(folds) * len(seeds)
    omitted = possible - len(runs)
    ready = bool(runs) and (spec["coverage"] == "selected" or omitted == 0)
    omissions = spec.get("omissions", [])
    if type(omissions) is not list:
        raise SearchError("omissions must be a list")
    omitted_docs = {}
    for item in omissions:
        _fields(item, ("choices", "combine", "fold", "seed", "rationale"))
        if type(item["choices"]) is not dict or not item["choices"]:
            raise SearchError("omission choices required")
        choices = tuple(sorted((_identifier(k, "slot"), _identifier(v, "choice")) for k, v in item["choices"].items()))
        omission_connective = _connective(item["combine"])
        structure_id = lookup.get((omission_connective, choices))
        fold, seed = _identifier(item["fold"], "fold"), _integer(item["seed"], 1)
        key = f"{structure_id}:{fold}:{seed}"
        if structure_id is None or fold not in folds or seed not in seeds or key in runs or key in omitted_docs:
            raise SearchError("invalid or duplicate omitted budget identity")
        omitted_docs[key] = {"key": key, "rationale": _rationale(item["rationale"])}
    expected_omitted = {f"{structure_id}:{fold}:{seed}" for structure_id in structures
                        for fold in folds for seed in seeds} - set(runs)
    if set(omitted_docs) - expected_omitted:
        raise SearchError("omission does not match an omitted structure/fold/seed")
    evidence = _evidence_status(spec)
    validation = spec.get("validation", {})
    if type(validation) is not dict:
        raise SearchError("validation must be an object")
    if validation.get("holdout_accessed", False) is not False:
        raise SearchError("holdout evidence cannot be used for search planning")
    budget = spec.get("budget", {})
    _fields(budget, (), ("ordinary_backtests", "hyperopt_epochs", "suggest_hyperopt",
                         "startup_trials", "workers", "minimum_feedback_batches"))
    ordinary_total = sum(r["ordinary_backtests"] for r in runs.values())
    hyperopt_total = sum(r["hyperopt_epochs"] for r in runs.values())
    ordinary_cap = _integer(budget.get("ordinary_backtests", ordinary_total), 0)
    hyperopt_cap = _integer(budget.get("hyperopt_epochs", hyperopt_total), 0)
    if ordinary_total > ordinary_cap or hyperopt_total > hyperopt_cap:
        raise SearchError("planned work exceeds frozen aggregate budget cap")
    suggest = budget.get("suggest_hyperopt", False)
    if type(suggest) is not bool:
        raise SearchError("suggest_hyperopt must be boolean")
    suggestion_startup = _integer(budget.get("startup_trials", 80), 0)
    suggestion_workers = _integer(budget.get("workers", 4), 1)
    suggestion_batches = _integer(budget.get("minimum_feedback_batches", 10), 1)
    minimum_feedback_epochs = suggestion_startup + suggestion_workers * suggestion_batches
    suggestions = {}
    if suggest:
        remaining_cap = hyperopt_cap - hyperopt_total
        for key, run in runs.items():
            points = run["structure"]["parameter_points"]
            if run["method"] == "ordinary_grid" and points >= 100:
                candidate = min(1000, points, remaining_cap)
                suggestion = candidate if candidate >= minimum_feedback_epochs else 0
                suggestions[key] = {"suggested_epochs": suggestion,
                                    "heuristic_target": min(1000, max(500, points)),
                                    "minimum_feedback_epochs": minimum_feedback_epochs,
                                    "reason": ("aggregate budget or effective space cannot fit startup and minimum feedback"
                                               if not suggestion else "capped by parameter space and aggregate Hyperopt budget"
                                               if suggestion < min(1000, max(500, points)) else "500–1,000 epoch heuristic")}
                remaining_cap -= suggestion
    return {"schema": SPEC_SCHEMA, "coverage": spec["coverage"], "rationale": rationale,
            "ready_to_freeze": ready, "evidence": evidence, "validation": {"holdout_accessed": False},
            "possible_structures": len(structures), "possible_runs": possible, "omitted_runs": omitted,
            "total_hyperopt_epochs": hyperopt_total,
            "total_ordinary_grid_points": ordinary_total,
            "budget": {"ordinary_backtests": ordinary_cap, "hyperopt_epochs": hyperopt_cap,
                       "suggest_hyperopt": suggest, "startup_trials": suggestion_startup,
                       "workers": suggestion_workers, "minimum_feedback_batches": suggestion_batches},
            "hyperopt_suggestions": suggestions,
            "runs": runs, "omitted": omitted_docs, "omissions_complete": set(omitted_docs) == expected_omitted,
            "catalog": structures}


@_guard_shapes
def plan_search(spec: Mapping[str, Any]) -> dict:
    return _plan_search(spec)


def _validate_inventory(plan: dict, records: Any, input_hashes: dict[str, str]) -> dict[str, Any]:
    if type(records) is not list:
        raise SearchError("inventory must be a list")
    seen_jobs = set()
    result: dict[str, dict[str, Any]] = {key: {"verified_ordinary_backtests": 0, "inflight_ordinary_backtests": 0,
                    "verified_hyperopt_epochs": 0, "inflight_hyperopt_epochs": 0,
                    "covered_points": {}, "hyperopt_points": {}, "trade_path_hashes": [],
                    "unavailable_paths": 0, "parameter_validation_gaps": []}
              for key in plan["runs"]}
    normalized_records: list[dict[str, Any]] = []
    for record in records:
        _fields(record, ("run_key", "native_job_id", "status", "method", "evaluations", "input_hashes"),
                ("parameters", "trade_path_hashes", "evidence_verified", "evidence_scope", "reason",
                 "parameter_status", "raw_parameters"))
        key = record["run_key"]
        if key not in result:
            raise SearchError("inventory references a run outside this frozen budget")
        job_id = _identifier(record["native_job_id"], "native job identity")
        if job_id in seen_jobs:
            raise SearchError("duplicate native job in frozen inventory")
        seen_jobs.add(job_id)
        status, method = record["status"], record["method"]
        if status not in {"verified", "inflight"} or method not in {"ordinary_grid", "hyperopt"}:
            raise SearchError("invalid inventory status or method")
        if status == "inflight":
            _rationale(record.get("reason", "in-flight native work"))
        run = plan["runs"][key]
        if (method == "ordinary_grid" and not run["ordinary_backtests"]) or (
                method == "hyperopt" and not run["hyperopt_epochs"]):
            raise SearchError("inventory method is not budgeted for the frozen run")
        if _input_hashes(record["input_hashes"]) != input_hashes:
            raise SearchError("inventory input hashes do not match the frozen plan")
        count = _integer(record["evaluations"], 1)
        params = record.get("parameters", [])
        if type(params) is not list:
            raise SearchError("inventory parameters must be a list")
        if status == "verified" and (record.get("evidence_verified") is not True or
                                      record.get("evidence_scope") != "training"):
            raise SearchError("verified inventory needs verified training evidence")
        if method == "ordinary_grid":
            if len(params) != count:
                raise SearchError("grid inventory must identify every covered legal point")
            for point in params:
                normalized = _normalize_point(point, plan["runs"][key]["structure"])
                point_id = sha256(canonical_json(normalized))
                if point_id in result[key]["covered_points"]:
                    raise SearchError("duplicate covered grid point in inventory")
                result[key]["covered_points"][point_id] = status
            bucket = f"{status}_ordinary_backtests"
        else:
            normalized_params = []
            parameter_status = record.get("parameter_status", "normalized" if params else "raw_unmapped")
            if parameter_status == "normalized":
                for point in params:
                    normalized_params.append(_normalize_point(point, run["structure"]))
            elif parameter_status == "raw_unmapped":
                if params or type(record.get("raw_parameters", [])) is not list:
                    raise SearchError("raw-only inventory must not claim normalized parameter points")
                if status == "verified":
                    result[key]["parameter_validation_gaps"].append({"native_job_id": job_id,
                        "reason": "prior Hyperopt parameter names were not mapped to registered indicator slots"})
            else:
                raise SearchError("inventory parameter_status must be normalized or raw_unmapped")
            if len({canonical_json(p) for p in normalized_params}) > count:
                raise SearchError("inventory unique parameters exceed evaluations")
            for point in normalized_params:
                result[key]["hyperopt_points"][sha256(canonical_json(point))] = status
            bucket = f"{status}_hyperopt_epochs"
        result[key][bucket] += count
        paths = record.get("trade_path_hashes", [])
        if type(paths) is not list or any(type(x) is not str or not _DIGEST.fullmatch(x) for x in paths):
            raise SearchError("trade path identities must be SHA-256 digests")
        if len(paths) > count:
            raise SearchError("trade path identities exceed verified evaluations")
        if status == "verified":
            result[key]["trade_path_hashes"].extend(paths)
            result[key]["unavailable_paths"] += max(0, count - len(paths))
        normalized_records.append({**record, "parameters": params, "trade_path_hashes": paths})
    for key, row in result.items():
        run = plan["runs"][key]
        ordinary_budget = run["ordinary_backtests"]
        hyperopt_budget = run["hyperopt_epochs"]
        if row["verified_ordinary_backtests"] + row["inflight_ordinary_backtests"] > ordinary_budget:
            raise SearchError("inventory exceeds frozen ordinary-backtest budget")
        if row["verified_hyperopt_epochs"] + row["inflight_hyperopt_epochs"] > hyperopt_budget:
            raise SearchError("inventory exceeds frozen Hyperopt-epoch budget")
        row["trade_path_hashes"] = sorted(set(row["trade_path_hashes"]))
    return {"runs": result, "jobs": normalized_records}


@_guard_shapes
def freeze_search_budget(spec: Mapping[str, Any], input_hashes: Mapping[str, str]) -> dict:
    """Freeze the canonical plan and every input digest; caller retains manifest_sha256."""
    plan = plan_search(spec)
    if not plan["ready_to_freeze"]:
        raise SearchError("incomplete structure/fold/seed budget scope")
    if not plan["omissions_complete"]:
        raise SearchError("each omitted structure/fold/seed needs an exclusion rationale")
    if plan["evidence"]["status"] != "sufficient":
        raise SearchError("training evidence is insufficient for freeze")
    declared = plan["evidence"]["input_hashes"]
    supplied = _input_hashes(dict(input_hashes))
    if supplied != declared:
        raise SearchError("frozen input hashes differ from evidence identity")
    plan["inventory"] = _validate_inventory(plan, spec.get("inventory", []), supplied)
    for key, summary in plan["inventory"]["runs"].items():
        run = plan["runs"][key]
        if (summary["verified_ordinary_backtests"] + summary["inflight_ordinary_backtests"] >
                run["ordinary_backtests"] or summary["verified_hyperopt_epochs"] +
                summary["inflight_hyperopt_epochs"] > run["hyperopt_epochs"]):
            raise SearchError("prior and in-flight work exceeds the frozen per-run allocation")
    body = {"schema": FREEZE_SCHEMA, "plan": plan, "input_hashes": supplied}
    raw = canonical_json(body)
    return {"manifest": body, "manifest_sha256": sha256(raw)}


def _checked_frozen(frozen: Mapping[str, Any]) -> tuple[dict, str]:
    if not isinstance(frozen, Mapping) or set(frozen) != {"manifest", "manifest_sha256"}:
        raise SearchError("invalid frozen search object")
    manifest = frozen["manifest"]
    if type(manifest) is not dict or manifest.get("schema") != FREEZE_SCHEMA:
        raise SearchError("unsupported frozen search manifest")
    _fields(manifest, ("schema", "plan", "input_hashes"))
    if type(manifest["plan"]) is not dict or type(manifest["plan"].get("runs")) is not dict:
        raise SearchError("malformed frozen plan")
    actual = sha256(canonical_json(manifest))
    if frozen["manifest_sha256"] != actual:
        raise SearchError("frozen manifest hash mismatch")
    _input_hashes(manifest.get("input_hashes"))
    return manifest, actual


@_guard_shapes
def reconcile_search(frozen: Mapping[str, Any], receipts: Iterable[Mapping[str, Any]]) -> dict:
    """Reconcile prior, in-flight, ordinary grid, and Hyperopt native receipts."""
    manifest, manifest_hash = _checked_frozen(frozen)
    plan, runs = manifest["plan"], manifest["plan"]["runs"]
    if not isinstance(receipts, Iterable) or isinstance(receipts, (str, bytes, Mapping)):
        raise SearchError("receipts must be a list of objects")
    inventory = plan.get("inventory", {"runs": {}, "jobs": []})
    inventory_by_id = {item["native_job_id"]: item for item in inventory["jobs"]}
    seen: dict[str, dict] = {}
    rank = {"pending": 0, "running": 1, "completed": 2, "failed": 2, "not_run": 2}
    for receipt in receipts:
        _fields(receipt, ("run_key", "native_job_id", "method", "state", "admitted", "input_hashes"),
                ("ordinary_backtests_completed", "epochs_completed", "reserved_evaluations", "parameters",
                 "parameter_status", "raw_parameters", "feedback_batches", "evidence_verified",
                 "evidence_scope", "trade_path_hashes", "reason"))
        key, native_id = receipt["run_key"], _identifier(receipt["native_job_id"], "native job identity")
        if key not in runs or receipt["method"] not in {"ordinary_grid", "hyperopt"}:
            raise SearchError("receipt references an unplanned run or method")
        method, run = receipt["method"], runs[key]
        if (method == "ordinary_grid" and not run["ordinary_backtests"]) or (
                method == "hyperopt" and not run["hyperopt_epochs"]):
            raise SearchError("receipt method is outside the frozen per-run allocation")
        if type(receipt["admitted"]) is not bool or _input_hashes(receipt["input_hashes"]) != manifest["input_hashes"]:
            raise SearchError("receipt admission or input identity is invalid")
        state = receipt["state"]
        if state not in rank:
            raise SearchError("invalid receipt state")
        if state in {"failed", "not_run"}:
            _rationale(receipt.get("reason"))
        normalized = dict(receipt)
        prior = seen.get(native_id)
        if prior:
            stable = ("run_key", "native_job_id", "method", "admitted", "input_hashes")
            if any(prior[name] != normalized[name] for name in stable):
                raise SearchError("conflicting native job identity")
            if rank[prior["state"]] > rank[state]:
                continue
            if rank[prior["state"]] == rank[state]:
                if canonical_json(prior) != canonical_json(normalized):
                    raise SearchError("conflicting receipts for one native job state")
                continue
        seen[native_id] = normalized

    rows = {}
    for key, run in runs.items():
        prior = inventory["runs"].get(key, {})
        row = {"method": run["method"], "planned_ordinary_backtests": run["ordinary_backtests"],
               "planned_hyperopt_epochs": run["hyperopt_epochs"],
               "prior_verified_ordinary_backtests": prior.get("verified_ordinary_backtests", 0),
               "inflight_ordinary_backtests": prior.get("inflight_ordinary_backtests", 0),
               "prior_verified_hyperopt_epochs": prior.get("verified_hyperopt_epochs", 0),
               "inflight_hyperopt_epochs": prior.get("inflight_hyperopt_epochs", 0),
               "actual_ordinary_backtests": prior.get("verified_ordinary_backtests", 0),
               "actual_hyperopt_epochs": prior.get("verified_hyperopt_epochs", 0),
               "unique_parameters": set(prior.get("hyperopt_points", {})),
               "grid_points": dict(prior.get("covered_points", {})),
               "trade_paths": set(prior.get("trade_path_hashes", [])),
               "trade_path_identity_unavailable": prior.get("unavailable_paths", 0),
               "parameter_validation_gaps": list(prior.get("parameter_validation_gaps", [])),
               "feedback_batches": 0,
               "native_jobs": sum(item["run_key"] == key for item in inventory["jobs"]),
               "admitted": bool(prior.get("verified_ordinary_backtests", 0) or
                                prior.get("verified_hyperopt_epochs", 0) or
                                prior.get("inflight_ordinary_backtests", 0) or
                                prior.get("inflight_hyperopt_epochs", 0)),
               "failed_jobs": 0, "not_run_reason": None}
        rows[key] = row

    for native_id, receipt in seen.items():
        key, method, state = receipt["run_key"], receipt["method"], receipt["state"]
        row, run = rows[key], runs[key]
        prior_job = inventory_by_id.get(native_id)
        if prior_job:
            if (prior_job["run_key"] != key or prior_job["method"] != method or
                    prior_job["input_hashes"] != manifest["input_hashes"]):
                raise SearchError("receipt conflicts with its frozen inventory identity")
            if prior_job["status"] == "verified":
                if state != "completed":
                    raise SearchError("verified inventory conflicts with a nonterminal receipt")
                if receipt.get("evidence_verified") is not True or receipt.get("evidence_scope") != "training":
                    raise SearchError("verified inventory duplicate lacks verified training evidence")
                if method == "ordinary_grid":
                    if receipt.get("ordinary_backtests_completed", 1) != prior_job["evaluations"]:
                        raise SearchError("verified inventory duplicate has different grid accounting")
                    if {canonical_json(_normalize_point(p, run["structure"])) for p in receipt.get("parameters", [])} != {
                            canonical_json(_normalize_point(p, run["structure"])) for p in prior_job.get("parameters", [])}:
                        raise SearchError("verified inventory duplicate has different parameter points")
                elif receipt.get("epochs_completed") != prior_job["evaluations"]:
                    raise SearchError("verified inventory duplicate has different Hyperopt accounting")
                elif {canonical_json(_normalize_point(p, run["structure"])) for p in receipt.get("parameters", [])} != {
                        canonical_json(_normalize_point(p, run["structure"])) for p in prior_job.get("parameters", [])}:
                    raise SearchError("verified inventory duplicate has different Hyperopt parameters")
                if set(receipt.get("trade_path_hashes", [])) != set(prior_job.get("trade_path_hashes", [])):
                    raise SearchError("verified inventory duplicate has different trade-path identities")
                continue
            if state in {"pending", "running"}:
                continue
            count = _integer(prior_job["evaluations"], 1)
            if method == "ordinary_grid":
                row["inflight_ordinary_backtests"] -= count
                for point in prior_job.get("parameters", []):
                    row["grid_points"].pop(sha256(canonical_json(_normalize_point(point, run["structure"]))), None)
            else:
                row["inflight_hyperopt_epochs"] -= count
                for point in prior_job.get("parameters", []):
                    row["unique_parameters"].discard(sha256(canonical_json(_normalize_point(point, run["structure"]))))
        else:
            row["native_jobs"] += 1
        row["admitted"] |= receipt["admitted"]
        if state in {"pending", "running"}:
            reserved = _integer(receipt.get("reserved_evaluations", 1 if method == "ordinary_grid" else 0), 1)
            if method == "ordinary_grid" and reserved != 1:
                raise SearchError("each in-flight grid receipt reserves exactly one backtest")
            if method == "ordinary_grid":
                row["inflight_ordinary_backtests"] += reserved
            else:
                row["inflight_hyperopt_epochs"] += reserved
            continue
        if state == "failed":
            row["failed_jobs"] += 1
            row["not_run_reason"] = receipt["reason"]
            continue
        if state == "not_run":
            row["not_run_reason"] = receipt["reason"]
            continue
        if receipt.get("evidence_verified") is not True or receipt.get("evidence_scope") != "training":
            raise SearchError("completed receipt lacks verified training-only native evidence")
        paths = receipt.get("trade_path_hashes", [])
        if type(paths) is not list or any(type(x) is not str or not _DIGEST.fullmatch(x) for x in paths):
            raise SearchError("trade path identities must be SHA-256 digests")
        if len(paths) > (1 if method == "ordinary_grid" else
                         _integer(receipt.get("epochs_completed"), 1)):
            raise SearchError("trade path identities exceed completed evaluations")
        row["trade_paths"].update(paths)
        params = receipt.get("parameters", [])
        if type(params) is not list:
            raise SearchError("parameters must be a list of normalized points")
        if method == "ordinary_grid":
            count = _integer(receipt.get("ordinary_backtests_completed", 1), 1)
            if count != 1 or len(params) != 1:
                raise SearchError("one ordinary-grid native receipt must identify exactly one backtest point")
            point = _normalize_point(params[0], run["structure"])
            point_id = sha256(canonical_json(point))
            if point_id in row["grid_points"]:
                raise SearchError("ordinary grid point was already verified by another native job")
            row["grid_points"][point_id] = "verified"
            row["actual_ordinary_backtests"] += 1
            row["trade_path_identity_unavailable"] += int(not paths)
        else:
            epochs = _integer(receipt.get("epochs_completed"), 1)
            parameter_status = receipt.get("parameter_status", "normalized" if params else "raw_unmapped")
            if parameter_status == "normalized":
                for point in params:
                    normalized_point = _normalize_point(point, run["structure"])
                    row["unique_parameters"].add(sha256(canonical_json(normalized_point)))
            elif parameter_status == "raw_unmapped":
                if params or type(receipt.get("raw_parameters")) is not list:
                    raise SearchError("raw-only Hyperopt receipts must state raw_parameters without normalized points")
                row["parameter_validation_gaps"].append({"native_job_id": native_id,
                    "reason": "native strategy parameter names were not mapped to registered indicator slots"})
            else:
                raise SearchError("parameter_status must be normalized or raw_unmapped")
            if len(params) > epochs:
                raise SearchError("unique Hyperopt parameters exceed completed epochs")
            row["actual_hyperopt_epochs"] += epochs
            row["trade_path_identity_unavailable"] += max(0, epochs - len(paths))
            cfg = run["hyperopt"]
            expected_batches = max(0, epochs - cfg["startup_trials"]) // cfg["workers"]
            if receipt.get("feedback_batches", expected_batches) != expected_batches:
                raise SearchError("Hyperopt feedback batch count is inconsistent")
            row["feedback_batches"] += expected_batches

    all_trade_paths: set[str] = set()
    for key, row in rows.items():
        run = runs[key]
        ordinary_total = row["actual_ordinary_backtests"] + row["inflight_ordinary_backtests"]
        hyperopt_total = row["actual_hyperopt_epochs"] + row["inflight_hyperopt_epochs"]
        if ordinary_total > run["ordinary_backtests"] or hyperopt_total > run["hyperopt_epochs"]:
            raise SearchError("deduplicated receipts exceed frozen per-run budget")
        trade_paths = row.pop("trade_paths")
        all_trade_paths.update(trade_paths)
        row["distinct_trade_paths"] = len(trade_paths)
        row["unique_parameter_points"] = len(set(row["grid_points"]) | row["unique_parameters"])
        row["remaining_ordinary_backtests"] = run["ordinary_backtests"] - ordinary_total
        row["remaining_hyperopt_epochs"] = run["hyperopt_epochs"] - hyperopt_total
        row["coverage_gap"] = (max(0, run["ordinary_backtests"] - len(row["grid_points"])) +
                               max(0, run["hyperopt_epochs"] - row["actual_hyperopt_epochs"]))
        row["trade_path_identity_unavailable"] += max(0, row["actual_ordinary_backtests"] -
                                                     len(row["grid_points"]) - row["trade_path_identity_unavailable"])
        row["status"] = ("partial_or_failed" if row["failed_jobs"] else
                         "completed_unverified_parameters" if not row["coverage_gap"] and row["parameter_validation_gaps"] else
                         "completed_path_identity_missing" if not row["coverage_gap"] and row["trade_path_identity_unavailable"] else
                         "completed" if not row["coverage_gap"] and not row["inflight_ordinary_backtests"] and
                         not row["inflight_hyperopt_epochs"] else "in_progress" if row["admitted"] else "not_admitted")
        if "allocation" in run:
            row["allocation"] = run["allocation"]
        row["planned_feedback_batches"] = run["planned_feedback_batches"]
        row["not_run_reason"] = row["not_run_reason"] or run["admission"].get("reason")
        row["remaining_work_reason"] = ("Hyperopt epochs completed but parameter mapping is unverified"
            if row["parameter_validation_gaps"] else "evaluations complete but trade-path identities are missing"
            if not row["coverage_gap"] and row["trade_path_identity_unavailable"] else
            "all frozen evaluations are verified" if not row["coverage_gap"] else
            row["not_run_reason"] or "planned work has no verified native receipt")
        row["grid_point_ids"] = sorted(row.pop("grid_points"))
        row["unique_parameter_ids"] = sorted(row.pop("unique_parameters"))

    summary = {"planned_runs": len(rows), "admitted_runs": sum(r["admitted"] for r in rows.values()),
               "completed_runs": sum(r["status"] == "completed" for r in rows.values()),
               "planned_ordinary_backtests": plan["total_ordinary_grid_points"],
               "planned_hyperopt_epochs": plan["total_hyperopt_epochs"],
               "actual_ordinary_backtests": sum(r["actual_ordinary_backtests"] for r in rows.values()),
               "actual_hyperopt_epochs": sum(r["actual_hyperopt_epochs"] for r in rows.values()),
               "inflight_ordinary_backtests": sum(r["inflight_ordinary_backtests"] for r in rows.values()),
               "inflight_hyperopt_epochs": sum(r["inflight_hyperopt_epochs"] for r in rows.values()),
               "unique_parameter_points": sum(r["unique_parameter_points"] for r in rows.values()),
               "distinct_trade_paths": len(all_trade_paths),
               "trade_path_identity_unavailable": sum(r["trade_path_identity_unavailable"] for r in rows.values()),
               "holdout_used": False, "candidate_selected": False}
    return {"manifest_sha256": manifest_hash, "runs": rows, "summary": summary,
            "handoff": "Use ordinary backtests for baseline comparison, ablation, neighborhood and time validation; reserve final holdout for release review."}
