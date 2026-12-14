import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from fse.spec import ValidationError
from fse.web_export import export_snapshot
from fse.web_export import _fee, _safe_budget, _stage


JOB_ID = "12345678-1234-4234-8234-123456789abc"


class FakeStore:
    def tasks(self, *, limit=50, offset=0):
        return [] if offset else [{"task": "sample", "goal": "Test export"}]

    def task(self, task):
        return {"task": task, "goal": "Test export", "contract": {}, "jobs": [{
            "job_id": JOB_ID, "task": task, "iteration": 1, "state": "completed",
            "prepared_at": "2026-01-01T00:00:00Z",
        }]}

    def loop_get(self, task):
        return {"state": "active", "phase": "search", "step": 2,
                "budget_remaining": {"jobs": 3, "hyperopt_epochs": 250,
                                     "api_token": "never export"}}

    def job(self, job_id, *, include_spec=False):
        return {"job_id": job_id, "task": "sample", "iteration": 1, "state": "completed",
                "prepared_at": "2026-01-01T00:00:00Z", "spec": {
                    "baseline": {"version": "base-v0"},
                    "hypothesis": "Test hypothesis", "candidate": {"version": "v1", "parameters": {"x": 2}},
                    "execution": {"kind": "backtest", "options": {"fee": 0.001}},
                    "research_stage": "acceptance",
                    "scope": {"start": "2025-01-01", "end": "2026-01-01"},
                }}

    def result(self, job_id):
        return {"validated": True, "native": {"statistics": {
            "profit_total_abs": 12.5, "max_drawdown_account": Decimal("0.1234"), "total_trades": 9,
            "winrate": 0.5, "profit_factor": 1.2, "stake_currency": "USDT",
        }}}

    def events(self, *, after=0, limit=50):
        if after:
            return {"events": [], "next_cursor": after}
        return {"events": [{"cursor": 1, "kind": "job.completed", "job_id": JOB_ID,
                            "created_at": "2026-01-01T00:01:00Z"}], "next_cursor": 1}


class MovingStore(FakeStore):
    def __init__(self):
        self.tail_checked = False

    def events(self, *, after=0, limit=50):
        if after == 1 and self.tail_checked:
            return {"events": [{"cursor": 2, "kind": "job.updated", "job_id": JOB_ID}], "next_cursor": 2}
        if after == 1:
            self.tail_checked = True
        return super().events(after=after, limit=limit)


class WebExportTests(unittest.TestCase):
    def test_export_writes_details_before_overview_and_maps_percentage_points(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "snapshot"
            outcome = export_snapshot(FakeStore(), root)
            overview = json.loads((root / "overview.json").read_text(encoding="utf-8"))
            detail = json.loads((root / "jobs" / f"{JOB_ID}.json").read_text(encoding="utf-8"))
            self.assertEqual((outcome["tasks"], outcome["jobs"]), (1, 1))
            self.assertEqual(overview["schema_version"], 1)
            self.assertEqual(overview["jobs"][0]["mdd_pct"], 12.34)
            self.assertEqual(overview["jobs"][0]["win_pct"], 50)
            self.assertEqual(detail["parameters"], {"x": 2})
            self.assertEqual(detail["trade_rows"], [])
            self.assertEqual(overview["events"][0]["stage"], "job.completed")
            self.assertTrue(overview["snapshot"]["consistent"])
            self.assertEqual(overview["tasks"][0]["budget_remaining"], {"jobs": 3, "hyperopt_epochs": 250})
            self.assertEqual(detail["stage"], "acceptance")
            self.assertEqual(detail["fee"], "0.1%")
            self.assertEqual(detail["metrics_basis"], "native_fse_result")
            self.assertEqual(detail["baseline"], "base-v0")
            self.assertNotIn("parent", detail)
            self.assertEqual(detail["job_revision"], overview["jobs"][0]["job_revision"])
            self.assertEqual(len(overview["snapshot_id"]), 64)

    def test_deferred_loop_exports_phase_without_request_or_operator_override(self):
        class WaitingStore(FakeStore):
            def loop_get(self, task):
                return {"state": state, "awaiting_request_sha256": "a" * 64, "request": {"private": True}}

        for state in ("active", "paused"):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as temp:
                root = Path(temp) / "snapshot"
                export_snapshot(WaitingStore(), root)
                raw = (root / "overview.json").read_text(encoding="utf-8")
                task = json.loads(raw)["tasks"][0]
                self.assertNotIn("a" * 64, raw)
                self.assertNotIn("private", raw)
                if state == "active":
                    self.assertEqual(task["phase"], "awaiting_response")
                    self.assertEqual(task["next_action"], "verify_response")
                else:
                    self.assertNotIn("phase", task)
                    self.assertNotIn("next_action", task)

    def test_budget_stage_fee_projection_is_allowlisted_and_unknown_safe(self):
        self.assertEqual(_safe_budget({"jobs": 2, "password": 4, "extra": "secret"}), {"jobs": 2})
        self.assertEqual(_stage({"execution": {"kind": "hyperopt"}}), "search")
        self.assertEqual(_stage({"stage": "study"}), "study")
        self.assertEqual(_fee(0.001), "0.1%")
        self.assertIsNone(_fee("unknown"))

    def test_export_marks_event_stream_changes_during_snapshot(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "snapshot"
            export_snapshot(MovingStore(), root)
            overview = json.loads((root / "overview.json").read_text(encoding="utf-8"))
            self.assertFalse(overview["snapshot"]["consistent"])

    def test_export_refuses_symlink_replacement(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "snapshot"
            root.mkdir()
            target = Path(temp) / "target"
            target.write_text("leave intact", encoding="utf-8")
            link = root / "overview.json"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("Symlinks are unavailable")
            with self.assertRaises(ValidationError):
                export_snapshot(FakeStore(), root)
            self.assertEqual(target.read_text(encoding="utf-8"), "leave intact")


if __name__ == "__main__":
    unittest.main()
