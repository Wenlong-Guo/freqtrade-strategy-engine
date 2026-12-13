"""Release checks exercise the installed instructions and exact budget transfer."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from fse.integrity import skill_report
from fse.search import SearchError, plan_search


class PolicyInstallTest(unittest.TestCase):
    def test_private_overrides_detected(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            skills = root / ".agents/skills"
            package = Path(__file__).resolve().parents[1] / "skills"
            self.assertTrue(skill_report(root)["distribution"]["valid"])
            self.assertTrue(skill_report(root)["project"]["missing"])
            for p in package.rglob("*.md"):
                target = skills / p.relative_to(package)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(p.read_bytes())
            self.assertTrue(skill_report(root)["project"]["valid"])
            path = skills / "fse-loop/SKILL.md"
            path.write_text("overridden")
            self.assertEqual(skill_report(root)["project"]["changed"], ["fse-loop/SKILL.md"])

    def test_exact_allocations(self):
        from test_search import spec
        draft = spec(large=True)
        run = draft["runs"][0]
        for amount in [500, 501, 680, 850, 999, 1000]:
            run["epochs"] = amount
            run["allocation"] = dict(minimum=500, maximum=1000, effective_points=1100,
                                     uncovered_paths=amount, authorized=1000, time_capacity=1000)
            result = next(iter(plan_search(draft)["runs"].values()))
            self.assertEqual(result["allocation"]["selected"], amount)
            json.dumps(result["allocation"])
        run["allocation"]["uncovered_paths"] = 351
        run["epochs"] = 500
        self.assertEqual(plan_search(draft)["total_hyperopt_epochs"], 500)
        for key, value in [("time_capacity", 499), ("authorized", 499), ("uncovered_paths", 0),
                           ("effective_points", 10001), ("minimum", True)]:
            old = run["allocation"][key]
            run["allocation"][key] = value
            with self.assertRaises(SearchError):
                plan_search(draft)
            run["allocation"][key] = old
        run["epochs"] = 1001
        with self.assertRaises(SearchError):
            plan_search(draft)
