"""Hand-countable and large-budget contracts for the pure indicator search slice."""
import copy
import json
import unittest
from decimal import Decimal

from fse.search import SearchError, freeze_search_budget, grid_points, plan_search, reconcile_search
from fse.spec import encode_json, parse_json


HASHES = {"strategy": "a" * 64, "data": "b" * 64, "parameters": "c" * 64}


def atom(indicator, periods, thresholds):
    return {"indicator": indicator, "timeframe": "1h", "form": "lt",
            "domains": {"period": periods, "threshold": thresholds}}


def spec(*, large=False):
    if large:
        slots = {"momentum": {"optional": False, "options": {
            "rsi": atom("rsi", list(range(2, 102)), list(range(1, 101)))}}}
        folds, seeds = ["train"], [3]
        runs = [{"choices": {"momentum": "rsi"}, "combine": "AND", "fold": "train", "seed": 3,
                 "epochs": 500, "rationale": "bounded coarse search", "hyperopt": {
                     "freqtrade_version": "2026.10", "sampler": "TPESampler", "loss": "custom_loss_v1",
                     "seed": 3, "startup_trials": 80, "workers": 4, "stopping_rule": "500 or plateau"}}]
        coverage = "selected"
    else:
        slots = {
            "trend": {"optional": True, "options": {
                "ema": atom("ema", [10, 20], [1, 2]),
                "sma": atom("sma", [10], [1])}},
            "momentum": {"optional": True, "options": {
                "rsi": atom("rsi", [7, 14], [30, 40])}},
        }
        folds, seeds, runs, coverage = ["train-a"], [7], [], "selected"
    return {"schema": "fse-indicator-search/1", "slots": slots, "connectives": ["AND", "OR"],
            "constraints": ({"requires": [{"if": {"slot": "trend", "choice": "ema"},
                                           "then": {"slot": "momentum", "choice": "rsi"}}],
                            "excludes": [{"left": {"slot": "trend", "choice": "ema"},
                                          "right": {"slot": "trend", "choice": "sma"}}]}
                            if not large else {"requires": [], "excludes": []}),
            "folds": folds, "seeds": seeds, "coverage": coverage, "rationale": "training hypothesis",
            "runs": runs, "evidence": {"positive_examples": 4, "negative_examples": 5,
                                          "training_only": True, "input_hashes": HASHES},
            "validation": {"holdout_accessed": False}}


def explain_omissions(draft):
    plan = plan_search(draft)
    selected = {(tuple(sorted(run["choices"].items())), run["combine"], run["fold"], run["seed"])
                for run in draft["runs"]}
    draft["omissions"] = []
    for structure in plan["catalog"].values():
        for fold in draft["folds"]:
            for seed in draft["seeds"]:
                identity = (tuple(sorted(structure["choices"].items())), structure["combine"], fold, seed)
                if identity not in selected:
                    draft["omissions"].append({"choices": structure["choices"], "combine": structure["combine"],
                        "fold": fold, "seed": seed, "rationale": "outside this selected experiment"})
    return draft


class SearchPlanningTests(unittest.TestCase):
    def test_hand_count_valid_structures_and_constraints(self):
        draft = spec()
        plan = plan_search(draft)
        # Without constraints: trend-only/EMA is removed by requires, while optional
        # RSI and SMA plus both connectives yield a finite, deduplicated catalogue.
        catalog = plan["catalog"]
        self.assertTrue(catalog)
        self.assertEqual(len(catalog), plan["possible_structures"])
        self.assertEqual(plan["possible_structures"], 6)
        self.assertTrue(all(not (v["choices"].get("trend") == "ema" and
                                 v["choices"].get("momentum") != "rsi") for v in catalog.values()))
        self.assertTrue(all(v["parameter_points"] > 0 for v in catalog.values()))
        self.assertEqual(plan["possible_runs"], len(catalog))

    def test_budget_freeze_and_grid_reconciliation(self):
        draft = spec()
        plan = plan_search(draft)
        structure = next(iter(plan["catalog"].values()))
        choices, connective = structure["choices"], structure["combine"]
        draft["runs"] = [{"choices": choices, "combine": connective, "fold": "train-a", "seed": 7,
                          "epochs": 0, "rationale": "complete small grid"}]
        explain_omissions(draft)
        frozen = freeze_search_budget(draft, HASHES)
        self.assertEqual(len(frozen["manifest_sha256"]), 64)
        run_key = next(iter(frozen["manifest"]["plan"]["runs"]))
        count = frozen["manifest"]["plan"]["runs"][run_key]["structure"]["parameter_points"]
        points = grid_points(frozen, run_key)
        self.assertEqual(len(points), count)
        self.assertEqual(len({point["point_id"] for point in points}), count)
        receipts = [{"run_key": run_key, "native_job_id": f"grid-{i}", "method": "ordinary_grid",
                     "state": "completed", "admitted": True, "input_hashes": HASHES,
                     "ordinary_backtests_completed": 1, "parameters": [point["parameters"]],
                     "evidence_verified": True, "evidence_scope": "training",
                     "trade_path_hashes": [str(i + 1).zfill(64)]} for i, point in enumerate(points)]
        report = reconcile_search(frozen, [*receipts, copy.deepcopy(receipts[0])])
        self.assertEqual(report["summary"]["completed_runs"], 1)
        self.assertEqual(report["runs"][run_key]["actual_ordinary_backtests"], count)
        self.assertEqual(report["runs"][run_key]["distinct_trade_paths"], count)
        self.assertEqual(report["runs"][run_key]["coverage_gap"], 0)
        self.assertIsInstance(encode_json(report), str)
        self.assertIsInstance(json.dumps(report, allow_nan=False), str)
        self.assertFalse(report["summary"]["holdout_used"])
        self.assertFalse(report["summary"]["candidate_selected"])

    def test_large_hyperopt_budget_and_feedback_capacity(self):
        plan = plan_search(spec(large=True))
        run = next(iter(plan["runs"].values()))
        self.assertEqual(run["structure"]["parameter_points"], 10_000)
        self.assertEqual(plan["total_hyperopt_epochs"], 500)
        frozen = freeze_search_budget(spec(large=True), HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        report = reconcile_search(frozen, [{"run_key": key, "native_job_id": "hyperopt-1", "state": "completed",
            "admitted": True, "input_hashes": HASHES, "method": "hyperopt", "epochs_completed": 500,
            "parameters": [{"momentum": {"period": 12, "threshold": 30}}] * 500, "feedback_batches": 105,
            "evidence_verified": True, "evidence_scope": "training"}])
        row = report["runs"][key]
        self.assertEqual(row["actual_hyperopt_epochs"], 500)
        self.assertEqual(row["unique_parameter_points"], 1)
        self.assertEqual(row["feedback_batches"], 105)
        self.assertEqual(row["coverage_gap"], 0)

    def test_freeze_rejects_changed_input_and_incomplete_evidence(self):
        draft = spec(large=True)
        with self.assertRaisesRegex(SearchError, "differ"):
            freeze_search_budget(draft, {**HASHES, "strategy": "d" * 64})
        draft["evidence"]["negative_examples"] = 0
        with self.assertRaisesRegex(SearchError, "insufficient"):
            freeze_search_budget(draft, HASHES)

    def test_holdout_and_receipt_identity_guards(self):
        draft = spec(large=True)
        draft["folds"] = ["holdout"]
        draft["runs"][0]["fold"] = "holdout"
        with self.assertRaisesRegex(SearchError, "holdout"):
            plan_search(draft)
        draft = spec(large=True)
        frozen = freeze_search_budget(draft, HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        receipt = {"run_key": key, "native_job_id": "job-2", "method": "hyperopt", "state": "running", "admitted": True,
                   "input_hashes": {**HASHES, "data": "f" * 64}}
        with self.assertRaisesRegex(SearchError, "input identity"):
            reconcile_search(frozen, [receipt])

    def test_tampered_manifest_and_false_evidence_scope_rejected(self):
        frozen = freeze_search_budget(spec(large=True), HASHES)
        tampered = copy.deepcopy(frozen)
        tampered["manifest"]["input_hashes"]["data"] = "d" * 64
        with self.assertRaisesRegex(SearchError, "manifest hash"):
            reconcile_search(tampered, [])
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        receipt = {"run_key": key, "native_job_id": "job-3", "method": "hyperopt", "state": "completed", "admitted": True,
                   "input_hashes": HASHES, "epochs_completed": 500,
                   "parameters": [{"momentum": {"period": 12, "threshold": 30}}],
                   "evidence_verified": True, "evidence_scope": "holdout"}
        with self.assertRaisesRegex(SearchError, "training-only"):
            reconcile_search(frozen, [receipt])

    def test_receipt_snapshots_reconcile_by_native_job_identity(self):
        frozen = freeze_search_budget(spec(large=True), HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        running = {"run_key": key, "native_job_id": "job-progress", "method": "hyperopt", "state": "running", "admitted": True,
                   "input_hashes": HASHES}
        completed = {**running, "state": "completed", "epochs_completed": 500,
                     "parameters": [{"momentum": {"period": 12, "threshold": 30}}],
                     "evidence_verified": True, "evidence_scope": "training", "feedback_batches": 105}
        report = reconcile_search(frozen, [running, completed])
        self.assertEqual(report["runs"][key]["native_jobs"], 1)
        self.assertEqual(report["runs"][key]["actual_hyperopt_epochs"], 500)

    def test_inventory_deducts_verified_and_inflight_grid_points(self):
        draft = spec()
        catalog = plan_search(draft)["catalog"]
        structure = next(item for item in catalog.values() if item["parameter_points"] >= 2)
        draft["runs"] = [{"choices": structure["choices"], "combine": structure["combine"],
                          "fold": "train-a", "seed": 7, "epochs": 0, "rationale": "grid"}]
        explain_omissions(draft)
        initial = freeze_search_budget(draft, HASHES)
        key = next(iter(initial["manifest"]["plan"]["runs"]))
        candidates = grid_points(initial, key)
        draft["inventory"] = [
            {"run_key": key, "native_job_id": "prior-grid", "status": "verified", "method": "ordinary_grid",
             "evaluations": 1, "parameters": [candidates[0]["parameters"]], "input_hashes": HASHES,
             "evidence_verified": True, "evidence_scope": "training", "trade_path_hashes": ["1" * 64]},
            {"run_key": key, "native_job_id": "active-grid", "status": "inflight", "method": "ordinary_grid",
             "evaluations": 1, "parameters": [candidates[1]["parameters"]], "input_hashes": HASHES,
             "reason": "native backtest still running"},
        ]
        frozen = freeze_search_budget(draft, HASHES)
        pending = grid_points(frozen, key)
        self.assertEqual(len(pending), len(candidates) - 2)
        self.assertNotIn(candidates[0]["point_id"], {x["point_id"] for x in pending})
        report = reconcile_search(frozen, [])
        row = report["runs"][key]
        self.assertEqual(row["prior_verified_ordinary_backtests"], 1)
        self.assertEqual(row["inflight_ordinary_backtests"], 1)
        self.assertEqual(row["remaining_ordinary_backtests"], len(candidates) - 2)
        self.assertIn("no verified native receipt", row["remaining_work_reason"])

    def test_global_and_per_run_caps_prevent_multi_receipt_overrun(self):
        draft = spec(large=True)
        key_run = draft["runs"][0]
        key_run["budget"] = {"ordinary_backtests": 0, "hyperopt_epochs": 500}
        del key_run["epochs"]
        plan = plan_search(draft)
        self.assertEqual(plan["runs"][next(iter(plan["runs"]))]["hyperopt_epochs"], 500)
        draft["budget"] = {"ordinary_backtests": 0, "hyperopt_epochs": 499}
        with self.assertRaisesRegex(SearchError, "aggregate budget"):
            plan_search(draft)

        frozen = freeze_search_budget(spec(large=True), HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        params = [{"momentum": {"period": 12, "threshold": 30}}]
        receipts = [{"run_key": key, "native_job_id": f"hyper-{i}", "method": "hyperopt",
            "state": "completed", "admitted": True, "input_hashes": HASHES,
            "epochs_completed": epochs, "parameters": params, "feedback_batches": (epochs - 80) // 4,
            "evidence_verified": True, "evidence_scope": "training"}
            for i, epochs in enumerate((300, 201))]
        with self.assertRaisesRegex(SearchError, "exceed frozen per-run budget"):
            reconcile_search(frozen, receipts)

    def test_raw_hyperopt_parameters_are_reported_unverified_and_paths_missing(self):
        frozen = freeze_search_budget(spec(large=True), HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        report = reconcile_search(frozen, [{"run_key": key, "native_job_id": "raw-hyper", "method": "hyperopt",
            "state": "completed", "admitted": True, "input_hashes": HASHES, "epochs_completed": 500,
            "parameter_status": "raw_unmapped", "raw_parameters": [{"buy_rsi": 30}], "feedback_batches": 105,
            "evidence_verified": True, "evidence_scope": "training"}])
        row = report["runs"][key]
        self.assertEqual(row["actual_hyperopt_epochs"], 500)
        self.assertEqual(row["unique_parameter_points"], 0)
        self.assertEqual(len(row["parameter_validation_gaps"]), 1)
        self.assertEqual(row["trade_path_identity_unavailable"], 500)
        self.assertIsInstance(encode_json(report), str)
        self.assertIsInstance(json.dumps(report, allow_nan=False), str)

    def test_decimal_domains_and_malformed_nested_shapes(self):
        draft = spec(large=True)
        draft["slots"]["momentum"]["options"]["rsi"] = atom("rsi", [7], [Decimal("30.25"), Decimal("30.5")])
        # Keep this as an offline draft, with the default legacy budget capped by its space.
        draft["runs"][0]["epochs"] = 2
        draft["runs"][0]["hyperopt"]["startup_trials"] = 0
        draft["runs"][0]["hyperopt"]["workers"] = 1
        parsed = parse_json(__import__("json").dumps(draft, default=str))
        parsed["slots"]["momentum"]["options"]["rsi"]["domains"]["threshold"] = [Decimal("30.25"), Decimal("30.5")]
        plan = plan_search(parsed)
        self.assertEqual(next(iter(plan["runs"].values()))["structure"]["parameter_points"], 2)
        malformed = spec(large=True)
        malformed["constraints"] = {"requires": [None], "excludes": []}
        with self.assertRaises(SearchError):
            plan_search(malformed)
        malformed = spec(large=True)
        malformed["runs"][0]["budget"] = "not-an-object"
        with self.assertRaises(SearchError):
            plan_search(malformed)

    def test_fold_timerange_spaces_and_capped_hyperopt_suggestion(self):
        draft = spec(large=True)
        draft["fold_windows"] = {"train": "20260101-20260301"}
        draft["runs"][0]["hyperopt"]["spaces"] = ["buy", "sell"]
        plan = plan_search(draft)
        run = next(iter(plan["runs"].values()))
        self.assertEqual(run["timerange"], "20260101-20260301")
        self.assertEqual(run["hyperopt"]["spaces"], ["buy", "sell"])

        grid = spec(large=True)
        grid["runs"][0]["epochs"] = 0
        grid["runs"][0].pop("hyperopt")
        grid["budget"] = {"ordinary_backtests": 10_000, "hyperopt_epochs": 600,
                          "suggest_hyperopt": True, "startup_trials": 80, "workers": 4,
                          "minimum_feedback_batches": 10}
        plan = plan_search(grid)
        suggestion = next(iter(plan["hyperopt_suggestions"].values()))
        self.assertEqual(suggestion["suggested_epochs"], 600)
        self.assertEqual(suggestion["minimum_feedback_epochs"], 120)

    def test_inflight_inventory_is_replaced_by_its_terminal_receipt(self):
        draft = spec()
        structure = next(item for item in plan_search(draft)["catalog"].values()
                         if item["parameter_points"] >= 2)
        draft["runs"] = [{"choices": structure["choices"], "combine": structure["combine"],
                          "fold": "train-a", "seed": 7, "epochs": 0, "rationale": "grid"}]
        explain_omissions(draft)
        initial = freeze_search_budget(draft, HASHES)
        key = next(iter(initial["manifest"]["plan"]["runs"]))
        point = grid_points(initial, key)[0]
        draft["inventory"] = [{"run_key": key, "native_job_id": "active-grid", "status": "inflight",
            "method": "ordinary_grid", "evaluations": 1, "parameters": [point["parameters"]],
            "input_hashes": HASHES, "reason": "native backtest running"}]
        frozen = freeze_search_budget(draft, HASHES)
        receipt = {"run_key": key, "native_job_id": "active-grid", "method": "ordinary_grid",
            "state": "completed", "admitted": True, "input_hashes": HASHES,
            "ordinary_backtests_completed": 1, "parameters": [point["parameters"]],
            "evidence_verified": True, "evidence_scope": "training"}
        row = reconcile_search(frozen, [receipt])["runs"][key]
        self.assertEqual(row["actual_ordinary_backtests"], 1)
        self.assertEqual(row["inflight_ordinary_backtests"], 0)
        self.assertEqual(row["native_jobs"], 1)

    def test_trade_path_count_is_a_union_across_runs(self):
        draft = spec(large=True)
        draft["folds"] = ["train", "train2"]
        second = copy.deepcopy(draft["runs"][0])
        second["fold"] = "train2"
        draft["runs"].append(second)
        frozen = freeze_search_budget(draft, HASHES)
        keys = list(frozen["manifest"]["plan"]["runs"])
        receipts = [{"run_key": key, "native_job_id": f"shared-path-{i}", "method": "hyperopt",
            "state": "completed", "admitted": True, "input_hashes": HASHES, "epochs_completed": 1,
            "parameters": [{"momentum": {"period": 12, "threshold": 30}}],
            "feedback_batches": 0, "trade_path_hashes": ["f" * 64],
            "evidence_verified": True, "evidence_scope": "training"} for i, key in enumerate(keys)]
        report = reconcile_search(frozen, receipts)
        self.assertEqual(report["summary"]["actual_hyperopt_epochs"], 2)
        self.assertEqual(report["summary"]["distinct_trade_paths"], 1)

    def test_repeated_path_hashes_still_cover_each_verified_epoch(self):
        draft = spec(large=True)
        run = draft["runs"][0]
        run["epochs"] = 33
        run["hyperopt"]["startup_trials"] = 0
        run["hyperopt"]["workers"] = 1
        frozen = freeze_search_budget(draft, HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        paths = [f"{index % 22 + 1:064x}" for index in range(33)]
        report = reconcile_search(frozen, [{"run_key": key, "native_job_id": "repeated-paths",
            "method": "hyperopt", "state": "completed", "admitted": True, "input_hashes": HASHES,
            "epochs_completed": 33, "parameters": [{"momentum": {"period": 12, "threshold": 30}}],
            "feedback_batches": 33, "trade_path_hashes": paths,
            "evidence_verified": True, "evidence_scope": "training"}])
        self.assertEqual(report["summary"]["distinct_trade_paths"], 22)
        self.assertEqual(report["summary"]["trade_path_identity_unavailable"], 0)
        self.assertEqual(report["summary"]["completed_runs"], 1)

    def test_hyperopt_point_validation_does_not_expand_cartesian_space(self):
        draft = spec(large=True)
        draft["slots"]["momentum"]["options"]["rsi"] = atom(
            "rsi", list(range(2, 1002)), list(range(1, 1001)))
        frozen = freeze_search_budget(draft, HASHES)
        key = next(iter(frozen["manifest"]["plan"]["runs"]))
        run = frozen["manifest"]["plan"]["runs"][key]
        self.assertEqual(run["structure"]["parameter_points"], 1_000_000)
        report = reconcile_search(frozen, [{"run_key": key, "native_job_id": "million-point-space",
            "method": "hyperopt", "state": "completed", "admitted": True, "input_hashes": HASHES,
            "epochs_completed": 1, "parameters": [{"momentum": {"period": 500, "threshold": 20}}],
            "feedback_batches": 0, "evidence_verified": True, "evidence_scope": "training"}])
        self.assertEqual(report["runs"][key]["unique_parameter_points"], 1)


if __name__ == "__main__":
    unittest.main()
