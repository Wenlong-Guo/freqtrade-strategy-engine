import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from fse.spec import ValidationError
from fse.web_export import export_snapshot


JOB_ID = "12345678-1234-4234-8234-123456789abc"


class FakeStore:
    def tasks(self, *, limit=50, offset=0):
        return [] if offset else [{"task": "sample", "goal": "Test export"}]

    def task(self, task):
        return {"task": task, "goal": "Test export", "contract": {}, "jobs": [{
            "job_id": JOB_ID, "task": task, "iteration": 1, "state": "completed",
            "prepared_at": "2026-01-01T00:00:00Z",
        }]}

    def job(self, job_id, *, include_spec=False):
        return {"job_id": job_id, "task": "sample", "iteration": 1, "state": "completed",
                "prepared_at": "2026-01-01T00:00:00Z", "spec": {
                    "hypothesis": "Test hypothesis", "candidate": {"version": "v1", "parameters": {"x": 2}},
                    "execution": {"kind": "backtest"}, "scope": {"start": "2025-01-01", "end": "2026-01-01"},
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
