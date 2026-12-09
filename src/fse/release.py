"""Assess archived release evidence against the project's frozen policy.

Optional constraints.release fields are baseline_job (UUID) and comparison_gates,
a nonempty list of {metric, source, unit, op, delta_threshold}. Each gate tests
candidate metric minus baseline metric independently under base and stress fees.
An omitted comparison_gates field remains readable but cannot pass comparison.

Project audit findings.release must supply target_mode, windows, aggregate and
checks. Aggregate contains status, candidate_job, baseline_job, policy_sha256.
Each named check has status, stage (research or holdout) and archived result
artifacts [{job_id, path, sha256}]. The audit only supports review readiness.
"""

from __future__ import annotations

import operator
import re
from datetime import datetime
from decimal import Decimal
from typing import Any, cast

from .spec import (
    DIGEST,
    MAX_SPEC_BYTES,
    ValidationError,
    digest,
    encode_json,
    exact_object,
    identifier,
    parse_json,
)
from .store import Store

RANGE = re.compile(r"([0-9]{8})-([0-9]{8})")
JOB_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
STATUSES = {"pass", "fail", "insufficient_evidence"}
NATIVE_REFERENCES = ("baseline", "stress_candidate", "stress_baseline", "lookahead", "recursive")
PROJECT_CHECKS = {"holdout_usage", "prefix_causality", "warmup", "ablation", "parameter_neighborhood",
                  "time_forward", "adverse_execution", "dominant_period"}
COMPARISON_OPERATORS = {"<": operator.lt, "<=": operator.le, "==": operator.eq,
                        ">=": operator.ge, ">": operator.gt}
COMPARISON_SOURCE = "freqtrade_closed_trades"
COMPARISON_UNITS = {"total_trades": "count", "profit_total": "ratio", "max_drawdown_account": "ratio"}
REVIEW_KINDS = {"holdout_usage": "backtest", "prefix_causality": "lookahead", "warmup": "recursive",
                "ablation": "backtest", "parameter_neighborhood": "backtest", "time_forward": "backtest",
                "adverse_execution": "backtest", "dominant_period": "backtest"}
RESEARCH_CHECKS = {"ablation", "parameter_neighborhood", "time_forward", "adverse_execution", "dominant_period"}


def _window(value: Any) -> tuple[str, str]:
    match = RANGE.fullmatch(value) if isinstance(value, str) else None
    if match is None or match[1] >= match[2]:
        raise ValidationError("Use a closed-boundary UTC date range YYYYMMDD-YYYYMMDD with start before end.")
    try:
        for bound in match.groups():
            datetime.strptime(bound, "%Y%m%d")
    except ValueError:
        raise ValidationError("Release window contains an invalid calendar date.") from None
    return match[1], match[2]


def release_policy(value: Any) -> dict[str, Any]:
    required = {"target_mode", "windows", "stress_fee", "project_checks"}
    optional = {"baseline_job", "comparison_gates"}
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - (required | optional):
        raise ValidationError("Release policy requires target_mode, windows, stress_fee and project_checks.")
    policy = value
    identifier(policy["target_mode"], "target operating mode")
    windows = exact_object(policy["windows"], "training", "research", "holdout")
    training, research, holdout = (_window(windows[name]) for name in ("training", "research", "holdout"))
    if training[1] > research[0] or research[1] > holdout[0]:
        raise ValidationError("Training, research and holdout must be ordered and disjoint.")
    if (type(policy["stress_fee"]) not in (int, Decimal)
            or not Decimal(policy["stress_fee"]).is_finite() or not 0 < policy["stress_fee"] <= 1):
        raise ValidationError("Freeze a valid stress fee in the release policy.")
    checks = policy["project_checks"]
    if not isinstance(checks, list) or len(checks) > 32:
        raise ValidationError("project_checks must list up to 32 additional review checks.")
    names = {identifier(value, "project check") for value in checks}
    if len(names) != len(checks):
        raise ValidationError("Project review checks must be distinct.")
    if "baseline_job" in policy and (not isinstance(policy["baseline_job"], str)
                                     or not JOB_ID.fullmatch(policy["baseline_job"])):
        raise ValidationError("baseline_job must be a frozen UUID.")
    if "comparison_gates" in policy:
        gates = policy["comparison_gates"]
        if not isinstance(gates, list) or not 1 <= len(gates) <= 32:
            raise ValidationError("comparison_gates must contain 1–32 frozen numeric delta gates.")
        seen: set[tuple[str, str, str]] = set()
        for gate in gates:
            exact_object(gate, "metric", "source", "unit", "op", "delta_threshold")
            for field in ("metric", "source", "unit"):
                if not isinstance(gate[field], str) or not gate[field].strip():
                    raise ValidationError(f"comparison_gates.{field} must be nonempty.")
            if (not isinstance(gate["op"], str) or gate["op"] not in COMPARISON_OPERATORS
                    or type(gate["delta_threshold"]) not in (int, Decimal)
                    or not Decimal(gate["delta_threshold"]).is_finite()):
                raise ValidationError("Comparison gates need an explicit operator and finite delta threshold.")
            key = (gate["metric"], gate["source"], gate["op"])
            if key in seen:
                raise ValidationError("Duplicate comparative gate.")
            seen.add(key)
    return policy


def _inputs(spec: dict[str, Any], *roles: str) -> dict[str, str]:
    return {item["path"]: item["sha256"] for item in spec["inputs"] if item["role"] in roles}


def _same_candidate(left: dict[str, Any], right: dict[str, Any]) -> bool:
    roles = ("strategy", "dependency", "parameters")
    return left["candidate"] == right["candidate"] and _inputs(left, *roles) == _inputs(right, *roles)


def _combined(statuses: list[str]) -> str:
    if "fail" in statuses:
        return "fail"
    return "pass" if statuses and set(statuses) == {"pass"} else "insufficient_evidence"


class ReleaseReview:
    def __init__(self, store: Store, candidate: dict[str, Any], references: dict[str, str]):
        self.store = store
        self.job = candidate
        self.spec = candidate["spec"]
        self.options = self.spec["execution"]["options"]
        self.policy = release_policy(self.spec["constraints"].get("release"))
        self.references = references
        self.results: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self.artifacts: dict[str, dict[str, str]] = {}

    def _load(self, job_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if job_id not in self.results:
            job = self.store.job(job_id, include_spec=True)
            result = self.store.result(job_id)
            if result["state"] in {"completed", "failed"}:
                self.artifacts[job_id] = {row["path"]: row["sha256"] for row, _ in self.store.evidence(job_id)}
            self.results[job_id] = (job, result)
        return self.results[job_id]

    def _native(self, name: str, kind: str, *, fee: Decimal | int | None = None,
                baseline: bool = False) -> tuple[str, dict[str, Any]]:
        job_id = self.references.get(name)
        if job_id is None:
            return "insufficient_evidence", {}
        if name == "baseline" and self.policy.get("baseline_job", job_id) != job_id:
            return "fail", {}
        try:
            job, result = self._load(job_id)
        except ValidationError:
            return "insufficient_evidence", {}
        if result.get("validated") is not True or result.get("state") != "completed":
            return "insufficient_evidence", {}
        spec, native = job["spec"], result.get("native", {})
        options = spec["execution"]["options"]
        candidate = self.spec["baseline"]
        strategies = list(_inputs(spec, "strategy").values())
        identity = (spec["candidate"]["version"] == candidate["version"]
                    and strategies == [candidate["sha256"]]) if baseline else _same_candidate(spec, self.spec)
        current_native = self.results[self.job["job_id"]][1].get("native", {})
        version = current_native.get("freqtrade_version")
        if not isinstance(version, str) or not version or not isinstance(native, dict) or not native.get("freqtrade_version"):
            return "insufficient_evidence", {}
        if (not identity or spec["execution"]["kind"] != kind or native.get("kind", kind) != kind
                or spec["execution"]["engine"] != self.spec["execution"]["engine"]
                or native["freqtrade_version"] != version
                or _inputs(spec, "data", "config") != _inputs(self.spec, "data", "config")):
            return "fail", {}
        if kind == "backtest":
            statistics = native.get("statistics")
            if not isinstance(statistics, dict):
                return "insufficient_evidence", {}
            if (type(options.get("fee")) not in (int, Decimal) or options["fee"] != fee
                    or {key: value for key, value in options.items() if key != "fee"}
                    != {key: value for key, value in self.options.items() if key != "fee"}
                    or options.get("timerange") != self.policy["windows"]["holdout"]
                    or statistics.get("timerange") != options["timerange"]):
                return "fail", {}
        else:
            try:
                start, end = _window(options.get("timerange"))
            except ValidationError:
                return "insufficient_evidence", {}
            end_of_research = _window(self.policy["windows"]["research"])[1]
            start_of_holdout = _window(self.policy["windows"]["holdout"])[0]
            if start >= start_of_holdout or end > end_of_research:
                return "fail", {}
        return "pass", native

    @staticmethod
    def _metric(native: dict[str, Any], gate: dict[str, Any]) -> Decimal | None:
        if gate["source"] != COMPARISON_SOURCE:
            return None
        statistics = native.get("statistics", {})
        if not isinstance(statistics, dict):
            return None
        metric = gate["metric"]
        unit = (statistics.get("stake_currency") if metric == "profit_total_abs"
                else COMPARISON_UNITS.get(metric))
        value = statistics.get(metric)
        if unit != gate["unit"] or type(value) not in (int, Decimal):
            return None
        number = Decimal(cast(int | Decimal, value))
        return number if number.is_finite() else None

    def _comparison(self, candidate_job: str, baseline_job: str | None,
                    candidate_native: dict[str, Any], baseline_native: dict[str, Any],
                    identities: list[str]) -> tuple[str, dict[str, Any]]:
        details: dict[str, Any] = {
            "candidate_job": candidate_job, "baseline_job": baseline_job, "checks": [],
        }
        status = _combined(identities)
        if status != "pass":
            return status, details
        gates = self.policy.get("comparison_gates")
        if not gates or baseline_job is None:
            return "insufficient_evidence", details
        for label, job_id in (("candidate", candidate_job), ("baseline", baseline_job)):
            job, result = self.results[job_id]
            archive = result["native"].get("result_archive")
            details[f"{label}_evidence"] = {
                "input_sha256": job["input_sha256"], "result_sha256": result["result_sha256"],
                "archive_path": archive, "archive_sha256": self.artifacts.get(job_id, {}).get(archive),
            }
        details["window"] = self.policy["windows"]["holdout"]
        details["fee"] = self.results[candidate_job][0]["spec"]["execution"]["options"]["fee"]
        for gate in gates:
            candidate_value = self._metric(candidate_native, gate)
            baseline_value = self._metric(baseline_native, gate)
            check = dict(gate)
            if candidate_value is None or baseline_value is None:
                check["status"] = "insufficient_evidence"
            else:
                delta = candidate_value - baseline_value
                check.update(candidate_value=candidate_value, baseline_value=baseline_value,
                             delta=delta, status=("pass" if COMPARISON_OPERATORS[gate["op"]](
                                 delta, gate["delta_threshold"]) else "fail"))
            details["checks"].append(check)
        return _combined([item["status"] for item in details["checks"]]), details

    def _gates(self, native: dict[str, Any]) -> str:
        checks = native.get("gate_checks", [])
        if len(checks) != len(self.spec["gates"]):
            return "insufficient_evidence"
        for expected, actual in zip(self.spec["gates"], checks, strict=True):
            if any(actual.get(key) != value for key, value in expected.items()):
                return "fail"
        return _combined([row["status"] for row in checks])

    def _holdout_use(self) -> str:
        start, end = _window(self.policy["windows"]["holdout"])
        data = set(_inputs(self.spec, "data").values())
        for old in self.store.earlier_claims(self.job["job_id"]):
            if not data.intersection(_inputs(old, "data").values()):
                continue
            options = old["execution"]["options"]
            try:
                old_start, old_end = _window(options.get("timerange"))
            except ValidationError:
                return "insufficient_evidence"
            if start < old_end and old_start < end:
                return "fail"
        return "pass"

    def _audit_artifacts(self, name: str, stage: str, artifacts: list[Any]) -> tuple[str, str]:
        if not 1 <= len(artifacts) <= 32:
            raise ValidationError("Each project review check requires archived evidence.")
        if (stage not in {"research", "holdout"}
                or name == "holdout_usage" and stage != "holdout"
                or name in RESEARCH_CHECKS and stage != "research"):
            raise ValidationError("Project review stage does not match the expected policy window.")
        expected_start, expected_end = _window(self.policy["windows"][stage])
        found_primary: tuple[str, str] | None = None
        for item in artifacts:
            artifact = exact_object(item, "job_id", "path", "sha256")
            job_id, path, sha = artifact["job_id"], artifact["path"], artifact["sha256"]
            if (not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id)
                    or not isinstance(path, str) or not path.startswith("result/")
                    or not isinstance(sha, str) or not DIGEST.fullmatch(sha)):
                raise ValidationError("Project review evidence needs a native result artifact.")
            job, result = self._load(job_id)
            spec = job["spec"]
            options = spec["execution"]["options"]
            native = result.get("native", {})
            kind = spec["execution"]["kind"]
            if (result.get("validated") is not True or result.get("state") != "completed"
                    or job["task"] != self.job["task"] or spec["baseline"] != self.spec["baseline"]
                    or spec["execution"]["engine"] != self.spec["execution"]["engine"]
                    or native.get("kind") != kind
                    or _inputs(spec, "data", "config") != _inputs(self.spec, "data", "config")
                    or native.get("freqtrade_version") != self.results[self.job["job_id"]][1]["native"].get("freqtrade_version")
                    or (name in REVIEW_KINDS and kind != REVIEW_KINDS[name])
                    or (name in {"prefix_causality", "warmup"} and not _same_candidate(spec, self.spec))
                    or (name == "holdout_usage" and job_id != self.job["job_id"])):
                raise ValidationError("Project review artifact belongs to unrelated research.")
            start, end = _window(options.get("timerange"))
            if (start < expected_start or end > expected_end
                    or name == "holdout_usage" and options["timerange"] != self.policy["windows"]["holdout"]):
                raise ValidationError("Project review artifact uses the wrong stage or window.")
            if self.artifacts.get(job_id, {}).get(path) != sha:
                raise ValidationError("Project review artifact failed archived SHA-256 verification.")
            if path == native.get("result_archive"):
                found_primary = job_id, path
        if found_primary is None:
            raise ValidationError("Project review needs the native primary result artifact.")
        return found_primary

    def _audit(self, required: set[str]) -> tuple[dict[str, str], dict[str, Any]]:
        # A project analysis is a claim awaiting independent review, even with byte-verified artifacts.
        outcomes = dict.fromkeys(sorted(required), "insufficient_evidence")
        analysis_id = self.references.get("project_audit")
        details: dict[str, Any] = {"analysis_id": analysis_id, "status": "insufficient_evidence"}
        if analysis_id is None:
            details["reason"] = "missing_project_audit"
            return outcomes, details
        try:
            record = self.store.analysis(self.job["job_id"], analysis_id)["report"]
            review = exact_object(record["findings"].get("release"),
                                  "target_mode", "windows", "aggregate", "checks")
            aggregate = exact_object(review["aggregate"], "status", "candidate_job",
                                     "baseline_job", "policy_sha256")
            current = self.results[self.job["job_id"]][1]
            if (record["input_sha256"] != self.job["input_sha256"]
                    or record["result_sha256"] != current["result_sha256"]
                    or review["target_mode"] != self.policy["target_mode"]
                    or review["windows"] != self.policy["windows"]
                    or aggregate["candidate_job"] != self.job["job_id"]
                    or aggregate["baseline_job"] != self.references.get("baseline")
                    or aggregate["policy_sha256"] != digest(encode_json(self.policy))
                    or aggregate["status"] not in STATUSES
                    or not isinstance(review["checks"], dict)
                    or review["checks"].keys() != required):
                raise ValidationError("Project audit aggregate does not match the frozen release.")
            claims = review["checks"]
            primary_artifacts: set[tuple[str, str]] = set()
            coverage: dict[str, Any] = {}
            for name, entry in claims.items():
                claim = exact_object(entry, "status", "stage", "artifacts")
                if claim["status"] not in STATUSES or not isinstance(claim["artifacts"], list):
                    raise ValidationError("Invalid project review claim.")
                primary = self._audit_artifacts(name, claim["stage"], claim["artifacts"])
                if primary in primary_artifacts:
                    raise ValidationError("Independent project checks need distinct primary result evidence.")
                primary_artifacts.add(primary)
                coverage[name] = {"claimed_status": claim["status"], "stage": claim["stage"],
                                  "artifacts": claim["artifacts"]}
            if aggregate["status"] != _combined([item["claimed_status"] for item in coverage.values()]):
                raise ValidationError("Project audit aggregate contradicts its individual checks.")
            # Unsupported project claims remain unverified. Negative, evidenced claims may reject.
            for name, claim in coverage.items():
                if claim["claimed_status"] == "fail":
                    outcomes[name] = "fail"
            details.update(status=aggregate["status"], aggregate=aggregate, checks=coverage)
        except (ValidationError, KeyError, TypeError, AttributeError) as exc:
            details["reason"] = str(exc) if isinstance(exc, ValidationError) else "invalid_project_audit"
        return outcomes, details

    def assess(self) -> dict[str, Any]:
        job_id = self.job["job_id"]
        _, result = self._load(job_id)
        if (result.get("validated") is not True or result.get("state") != "completed"
                or self.spec["execution"]["kind"] != "backtest"):
            raise ValidationError("Release assessment requires a validated candidate backtest.")
        native = result["native"]
        fee = self.options.get("fee")
        holdout = self.policy["windows"]["holdout"]
        if (type(fee) not in (int, Decimal) or not Decimal(fee).is_finite()
                or not 0 <= fee < self.policy["stress_fee"]
                or self.options.get("timerange") != holdout or native.get("statistics", {}).get("timerange") != holdout):
            raise ValidationError("The candidate must have a frozen holdout backtest and explicit base and stress costs.")
        baseline, base_result = self._native("baseline", "backtest", fee=fee, baseline=True)
        stress, stress_result = self._native("stress_candidate", "backtest", fee=self.policy["stress_fee"])
        stress_baseline, stress_base_result = self._native("stress_baseline", "backtest",
                                                        fee=self.policy["stress_fee"], baseline=True)
        if baseline == "pass" and stress_baseline == "pass":
            base_spec = self.results[self.references["baseline"]][0]["spec"]
            stress_spec = self.results[self.references["stress_baseline"]][0]["spec"]
            if not _same_candidate(base_spec, stress_spec):
                stress_baseline = "fail"
        base_comparison, base_details = self._comparison(
            job_id, self.references.get("baseline"), native, base_result, [baseline])
        stress_comparison, stress_details = self._comparison(
            self.references.get("stress_candidate", ""), self.references.get("stress_baseline"),
            stress_result, stress_base_result, [stress, stress_baseline])
        lookahead, causal = self._native("lookahead", "lookahead")
        if lookahead == "pass":
            has_bias = causal["result"]["has_bias"]
            lookahead = ("fail" if has_bias is True else "pass"
                         if has_bias is False and causal["coverage"]["status"] == "evaluated" else "insufficient_evidence")
        recursive, warmup = self._native("recursive", "recursive")
        if recursive == "pass":
            recursive = ("fail" if warmup["result"]["indicator_lookahead"] == "detected" else "pass"
                         if warmup["coverage"]["status"] == "evaluated" else "insufficient_evidence")
        native_checks = {
            "base_comparison": base_comparison, "stress_comparison": stress_comparison,
            "base_gates": self._gates(native), "stress_gates": self._gates(stress_result),
            "lookahead": lookahead, "recursive": recursive, "holdout_use_in_store": self._holdout_use(),
        }
        required = PROJECT_CHECKS | set(self.policy["project_checks"])
        if self.policy["target_mode"] != "offline":
            required |= {"target_runtime"}
        project_checks, audit = self._audit(required)
        native_status = _combined(list(native_checks.values()))
        combined = _combined(list(native_checks.values()) + list(project_checks.values()))
        if combined == "fail":
            status = "rejected"
        elif native_status == "pass" and audit["status"] == "pass" and self.policy["target_mode"] == "offline":
            status = "ready_for_review"
        else:
            status = "insufficient_evidence"
        return {
            "input_sha256": self.job["input_sha256"], "result_sha256": result["result_sha256"],
            "summary": "Release evidence assessment recorded.",
            "findings": {"release_status": status, "target_mode": self.policy["target_mode"],
                         "windows": self.policy["windows"], "native_checks": native_checks,
                         "comparison_details": {"base": base_details, "stress": stress_details},
                         "project_checks": project_checks, "project_audit": audit,
                         "references": self.references},
        }


def release_report(store: Store, job_id: str, raw: bytes) -> dict[str, Any]:
    if len(raw) > MAX_SPEC_BYTES:
        raise ValidationError("Release references exceed 256 KiB.")
    references = parse_json(raw)
    if not isinstance(references, dict) or references.keys() - {*NATIVE_REFERENCES, "project_audit"}:
        raise ValidationError("Unsupported release evidence reference.")
    for name, value in references.items():
        expected = DIGEST if name == "project_audit" else JOB_ID
        if not isinstance(value, str) or not expected.fullmatch(value):
            raise ValidationError("Release references must use archived job or analysis identifiers.")
    if len({references[name] for name in NATIVE_REFERENCES if name in references}) != len(references.keys() & set(NATIVE_REFERENCES)):
        raise ValidationError("Each release check needs a distinct native job.")
    if job_id in references.values():
        raise ValidationError("Candidate release evidence requires independent comparison jobs.")
    return ReleaseReview(store, store.job(job_id, include_spec=True), references).assess()
