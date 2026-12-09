"""Fail-closed tests for frozen comparative and project release evidence."""

import copy
import hashlib
import unittest
from decimal import Decimal
from uuid import uuid4

from fse.release import PROJECT_CHECKS, release_policy, release_report
from fse.spec import ValidationError, digest, encode_json

TRAINING = "20200101-20220101"
RESEARCH = "20220101-20241001"
HOLDOUT = "20241001-20241101"
RESEARCH_RUN = "20240701-20240801"
GATE = {"metric": "profit_total", "source": "freqtrade_closed_trades", "unit": "ratio",
        "op": ">=", "threshold": Decimal("0.02")}
COMPARISON = {"metric": "profit_total", "source": "freqtrade_closed_trades", "unit": "ratio",
              "op": ">=", "delta_threshold": Decimal("0.005")}


class ArchivedStore:
    def __init__(self):
        self.jobs = {}
        self.results = {}
        self.artifacts = {}
        self.analyses = {}
        self.old_claims = []

    def job(self, job_id, *, include_spec=False):
        return self.jobs[job_id]

    def result(self, job_id):
        return self.results[job_id]

    def evidence(self, job_id):
        for path, content in self.artifacts[job_id].items():
            yield {"path": path, "sha256": hashlib.sha256(content).hexdigest()}, content

    def earlier_claims(self, job_id):
        return iter(self.old_claims)

    def analysis(self, job_id, analysis_id):
        return {"report": self.analyses[(job_id, analysis_id)]}

    def add(self, spec, *, task="experiment", profit="0.04", kind="backtest"):
        job_id = str(uuid4())
        frozen = copy.deepcopy(spec)
        frozen["execution"]["kind"] = kind
        input_sha = digest(encode_json(frozen))
        native = {"kind": kind, "freqtrade_version": "2026.10"}
        if kind == "backtest":
            native.update({
                "statistics": {"timerange": frozen["execution"]["options"]["timerange"],
                               "profit_total": Decimal(profit), "total_trades": 42,
                               "profit_total_abs": Decimal(100), "stake_currency": "USDT",
                               "max_drawdown_account": Decimal("0.10")},
                "gate_checks": [{**gate, "value": Decimal(profit),
                                 "status": "pass" if Decimal(profit) >= gate["threshold"] else "fail"}
                                for gate in frozen["gates"]],
                "result_archive": "result/backtest.zip",
            })
        elif kind == "lookahead":
            native.update({"result": {"has_bias": False}, "coverage": {"status": "evaluated"},
                           "result_archive": "result/lookahead.csv"})
        else:
            native.update({"result": {"indicator_lookahead": "none_detected"},
                           "coverage": {"status": "evaluated"}, "result_archive": "result/freqtrade.log"})
        self.jobs[job_id] = {"job_id": job_id, "task": task, "input_sha256": input_sha, "spec": frozen}
        self.results[job_id] = {"state": "completed", "validated": True, "native": native,
                                "result_sha256": digest(encode_json(native))}
        self.artifacts[job_id] = {native["result_archive"]: f"archived-{job_id}".encode()}
        return job_id


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.build()

    def build(self, mode="offline"):
        self.store = ArchivedStore()
        self.policy = {
            "target_mode": mode,
            "windows": {"training": TRAINING, "research": RESEARCH, "holdout": HOLDOUT},
            "stress_fee": Decimal("0.002"), "project_checks": [],
            "comparison_gates": [copy.deepcopy(COMPARISON)],
        }
        self.candidate_spec = {
            "baseline": {"version": "stable-1", "sha256": "b" * 64},
            "constraints": {"release": self.policy}, "gates": [copy.deepcopy(GATE)],
            "candidate": {"version": "candidate-2", "entrypoint": "Candidate", "parameters": {"period": 10}},
            "execution": {"kind": "backtest", "engine": "freqtrade",
                          "options": {"timerange": HOLDOUT, "fee": Decimal("0.001"), "timeframe": "1h"}},
            "inputs": [{"role": "strategy", "path": "strategies/candidate.py", "sha256": "c" * 64},
                       {"role": "dependency", "path": "indicators.py", "sha256": "f" * 64},
                       {"role": "parameters", "path": "params.json", "sha256": "1" * 64},
                       {"role": "config", "path": "config.json", "sha256": "d" * 64},
                       {"role": "data", "path": "data/candles.bin", "sha256": "e" * 64}],
        }
        self.candidate = self.store.add(self.candidate_spec, profit="0.06")
        self.baseline_spec = copy.deepcopy(self.candidate_spec)
        self.baseline_spec["candidate"] = {"version": "stable-1", "entrypoint": "Stable",
                                           "parameters": {"period": 8}}
        self.baseline_spec["inputs"][0]["sha256"] = "b" * 64
        self.baseline_spec["inputs"][2]["sha256"] = "2" * 64
        self.baseline = self.store.add(self.baseline_spec, profit="0.04")
        stressed = copy.deepcopy(self.candidate_spec)
        stressed["execution"]["options"]["fee"] = Decimal("0.002")
        self.stress_candidate = self.store.add(stressed, profit="0.05")
        stressed_baseline = copy.deepcopy(self.baseline_spec)
        stressed_baseline["execution"]["options"]["fee"] = Decimal("0.002")
        self.stress_baseline = self.store.add(stressed_baseline, profit="0.035")
        causal_spec = copy.deepcopy(self.candidate_spec)
        causal_spec["execution"]["options"] = {"timerange": RESEARCH_RUN}
        self.lookahead = self.store.add(causal_spec, kind="lookahead")
        self.recursive = self.store.add(causal_spec, kind="recursive")
        self.references = {"baseline": self.baseline, "stress_candidate": self.stress_candidate,
                           "stress_baseline": self.stress_baseline, "lookahead": self.lookahead,
                           "recursive": self.recursive}

    def report(self):
        return release_report(self.store, self.candidate, encode_json(self.references).encode())

    def replace_spec(self, job_id, spec):
        self.store.jobs[job_id]["spec"] = spec
        self.store.jobs[job_id]["input_sha256"] = digest(encode_json(spec))

    def audit(self, *, overrides=None, missing_aggregate=False):
        claims = {}
        for name in sorted(PROJECT_CHECKS | ({"target_runtime"} if self.policy["target_mode"] != "offline" else set())):
            stage = "holdout" if name == "holdout_usage" else "research"
            if name == "holdout_usage":
                job_id = self.candidate
            elif name == "prefix_causality":
                job_id = self.lookahead
            elif name == "warmup":
                job_id = self.recursive
            else:
                spec = copy.deepcopy(self.candidate_spec)
                spec["execution"]["options"]["timerange"] = RESEARCH_RUN
                job_id = self.store.add(spec)
            native = self.store.results[job_id]["native"]
            path = native["result_archive"]
            claims[name] = {"status": "pass", "stage": stage,
                            "artifacts": [{"job_id": job_id, "path": path,
                                           "sha256": hashlib.sha256(self.store.artifacts[job_id][path]).hexdigest()}]}
        if overrides:
            for name, change in overrides.items():
                claims[name].update(change)
        aggregate = {"status": "pass", "candidate_job": self.candidate,
                     "baseline_job": self.baseline, "policy_sha256": digest(encode_json(self.policy))}
        release = {"target_mode": self.policy["target_mode"], "windows": self.policy["windows"],
                   "checks": claims}
        if not missing_aggregate:
            release["aggregate"] = aggregate
        report = {"input_sha256": self.store.jobs[self.candidate]["input_sha256"],
                  "result_sha256": self.store.results[self.candidate]["result_sha256"],
                  "summary": "Independent project findings awaiting review", "findings": {"release": release}}
        analysis_id = digest(encode_json(report))
        self.store.analyses[(self.candidate, analysis_id)] = report
        self.references["project_audit"] = analysis_id
        return claims

    def test_frozen_policy_supports_legacy_and_rejects_implicit_direction(self):
        legacy = {key: value for key, value in self.policy.items() if key != "comparison_gates"}
        self.assertEqual(release_policy(legacy), legacy)
        self.replace_spec(self.candidate, {**self.candidate_spec, "constraints": {"release": legacy}})
        findings = self.report()["findings"]
        self.assertEqual(findings["native_checks"]["base_gates"], "pass")
        self.assertEqual(findings["native_checks"]["base_comparison"], "insufficient_evidence")
        self.assertEqual(findings["release_status"], "insufficient_evidence")
        invalid = copy.deepcopy(self.policy)
        invalid["comparison_gates"][0].pop("op")
        with self.assertRaises(ValidationError):
            release_policy(invalid)

    def test_numeric_delta_is_evaluated_at_base_and_stress(self):
        findings = self.report()["findings"]
        self.assertEqual(findings["native_checks"]["base_comparison"], "pass")
        self.assertEqual(findings["native_checks"]["stress_comparison"], "pass")
        base = findings["comparison_details"]["base"]
        self.assertEqual(base["checks"][0]["baseline_value"], Decimal("0.04"))
        self.assertEqual(base["checks"][0]["candidate_value"], Decimal("0.06"))
        self.assertEqual(base["checks"][0]["delta"], Decimal("0.02"))
        self.assertEqual(base["baseline_evidence"]["result_sha256"],
                         self.store.results[self.baseline]["result_sha256"])
        self.assertEqual(base["baseline_evidence"]["archive_sha256"],
                         hashlib.sha256(self.store.artifacts[self.baseline]["result/backtest.zip"]).hexdigest())

        self.store.results[self.stress_candidate]["native"]["statistics"]["profit_total"] = Decimal("0.03")
        findings = self.report()["findings"]
        self.assertEqual(findings["native_checks"]["stress_gates"], "pass")
        self.assertEqual(findings["native_checks"]["stress_comparison"], "fail")
        self.assertEqual(findings["comparison_details"]["stress"]["checks"][0]["delta"], Decimal("-0.005"))
        self.assertEqual(findings["release_status"], "rejected")

    def test_baseline_pin_and_stress_source_parameters_dependencies_must_match(self):
        policy = copy.deepcopy(self.policy)
        policy["baseline_job"] = str(uuid4())
        self.replace_spec(self.candidate, {**self.candidate_spec, "constraints": {"release": policy}})
        self.assertEqual(self.report()["findings"]["native_checks"]["base_comparison"], "fail")

        self.build()
        altered = copy.deepcopy(self.store.jobs[self.stress_baseline]["spec"])
        altered["inputs"][1]["sha256"] = "a" * 64
        self.replace_spec(self.stress_baseline, altered)
        self.assertEqual(self.report()["findings"]["native_checks"]["stress_comparison"], "fail")

        self.build()
        altered = copy.deepcopy(self.store.jobs[self.stress_baseline]["spec"])
        altered["candidate"]["parameters"]["period"] = 9
        self.replace_spec(self.stress_baseline, altered)
        self.assertEqual(self.report()["findings"]["native_checks"]["stress_comparison"], "fail")

        self.build()
        altered = copy.deepcopy(self.store.jobs[self.baseline]["spec"])
        altered["inputs"][0]["sha256"] = "a" * 64
        self.replace_spec(self.baseline, altered)
        self.assertEqual(self.report()["findings"]["native_checks"]["base_comparison"], "fail")

    def test_comparison_rejects_effective_options_and_data_drift(self):
        changed = copy.deepcopy(self.store.jobs[self.stress_baseline]["spec"])
        changed["execution"]["options"]["max_open_trades"] = 9
        self.replace_spec(self.stress_baseline, changed)
        self.assertEqual(self.report()["findings"]["native_checks"]["stress_comparison"], "fail")
        self.build()
        changed = copy.deepcopy(self.store.jobs[self.baseline]["spec"])
        changed["inputs"][-1]["sha256"] = "9" * 64
        self.replace_spec(self.baseline, changed)
        self.assertEqual(self.report()["findings"]["native_checks"]["base_comparison"], "fail")

    def test_missing_or_wrong_unit_comparison_evidence_never_passes(self):
        policy = copy.deepcopy(self.policy)
        policy["comparison_gates"][0]["unit"] = "percent"
        self.replace_spec(self.candidate, {**self.candidate_spec, "constraints": {"release": policy}})
        self.assertEqual(self.report()["findings"]["native_checks"]["base_comparison"], "insufficient_evidence")
        self.build()
        del self.store.results[self.baseline]["native"]["statistics"]["profit_total"]
        self.assertEqual(self.report()["findings"]["native_checks"]["base_comparison"], "insufficient_evidence")

    def test_absolute_gate_failure_remains_a_release_rejection(self):
        self.store.results[self.candidate]["native"]["gate_checks"][0]["status"] = "fail"
        findings = self.report()["findings"]
        self.assertEqual(findings["native_checks"]["base_gates"], "fail")
        self.assertEqual(findings["native_checks"]["base_comparison"], "pass")
        self.assertEqual(findings["release_status"], "rejected")

    def test_complete_project_packet_can_only_be_ready_for_review(self):
        policy = copy.deepcopy(self.policy)
        policy["baseline_job"] = self.baseline
        self.replace_spec(self.candidate, {**self.candidate_spec, "constraints": {"release": policy}})
        self.policy = policy
        self.audit()
        findings = self.report()["findings"]
        self.assertEqual(findings["release_status"], "ready_for_review")
        self.assertEqual(findings["project_audit"]["status"], "pass")
        self.assertEqual(set(findings["project_checks"].values()), {"insufficient_evidence"})

    def test_unrelated_archive_is_not_independent_project_evidence(self):
        claims = self.audit()
        unrelated = copy.deepcopy(self.candidate_spec)
        unrelated["execution"]["options"]["timerange"] = RESEARCH_RUN
        alien = self.store.add(unrelated, task="another-project")
        path = self.store.results[alien]["native"]["result_archive"]
        claims["ablation"]["artifacts"] = [{"job_id": alien, "path": path,
                                            "sha256": hashlib.sha256(self.store.artifacts[alien][path]).hexdigest()}]
        findings = self.report()["findings"]
        self.assertEqual(findings["project_audit"]["status"], "insufficient_evidence")
        self.assertEqual(findings["release_status"], "insufficient_evidence")
        self.assertEqual(findings["native_checks"]["base_comparison"], "pass")

    def test_legacy_audit_and_missing_stage_evidence_fail_closed(self):
        self.audit(missing_aggregate=True)
        findings = self.report()["findings"]
        self.assertEqual(findings["release_status"], "insufficient_evidence")
        self.assertEqual(findings["native_checks"]["stress_comparison"], "pass")
        self.assertEqual(findings["project_audit"]["status"], "insufficient_evidence")

        self.build()
        self.audit(overrides={"ablation": {"stage": "holdout"}})
        self.assertEqual(self.report()["findings"]["release_status"], "insufficient_evidence")

        self.build()
        self.audit(overrides={"holdout_usage": {"artifacts": []}})
        self.assertEqual(self.report()["findings"]["release_status"], "insufficient_evidence")

    def test_runtime_audit_does_not_support_dry_run_release(self):
        self.build(mode="dry_run")
        self.audit()
        findings = self.report()["findings"]
        self.assertEqual(findings["native_checks"]["base_comparison"], "pass")
        self.assertEqual(findings["release_status"], "insufficient_evidence")
        self.assertEqual(findings["project_checks"]["target_runtime"], "insufficient_evidence")


if __name__ == "__main__":
    unittest.main()
