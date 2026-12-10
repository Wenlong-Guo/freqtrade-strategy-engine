"""Run the public search CLI in a clean project without an FSE store."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path

import fse


class SearchCliTests(unittest.TestCase):
    def test_plan_freeze_and_account_for_three_legal_grid_points(self):
        env = os.environ.copy()
        source = Path(__file__).resolve().parents[1] / "src"
        executable = Path(sysconfig.get_path("scripts")) / ("fse.exe" if os.name == "nt" else "fse")
        argv = [sys.executable, "-m", "fse.cli"]
        if Path(fse.__file__).resolve().parents[1] == source:
            env["PYTHONPATH"] = str(source)
        elif executable.is_file():
            argv = [str(executable)]
        with tempfile.TemporaryDirectory(prefix="fse-search-project-") as temporary:
            root = Path(temporary)
            files = {"baseline": "candidate.py", "parameters": "effective.json", "trades": "training-trades.json"}
            for identity, content in (
                ("baseline", b"class SyntheticCandidate: pass\n"),
                ("parameters", b'{"period":7}\n'),
                ("trades", b'[{"id":"gain","profit":3},{"id":"loss","profit":-1}]\n'),
            ):
                (root / files[identity]).write_bytes(content)
            hashes = {key: hashlib.sha256((root / path).read_bytes()).hexdigest() for key, path in files.items()}
            choices = {"channel": "price"}
            spec = {
                "schema": "fse-indicator-search/1",
                "slots": {"channel": {"optional": False, "options": {
                    "price": {"indicator": "price", "timeframe": "1h", "form": "interval",
                              "endpoints": [True, False],
                              "domains": {"period": [7, 7], "lower": [15, 20, 20], "upper": [10, 20, 30]}},
                }}},
                "connectives": ["AND"], "folds": ["train-clean"], "seeds": [81], "coverage": "all",
                "rationale": "Compare an ordered price channel against a fixed synthetic baseline.",
                "runs": [{"choices": choices, "combine": "AND", "fold": "train-clean", "seed": 81,
                          "epochs": 0, "rationale": "Cover all distinct legal points."}],
                "evidence": {"positive_examples": 1, "negative_examples": 1, "training_only": True, "input_hashes": hashes},
                "validation": {"holdout_accessed": False},
            }

            def search(mode, payload, *args):
                process = subprocess.run([*argv, "search", mode, "--file", "-", *args],
                                         cwd=root, env=env, input=json.dumps(payload), text=True, capture_output=True,
                                         timeout=20, check=False)
                self.assertEqual(process.returncode, 0, process.stderr)
                return json.loads(process.stdout)

            plan = search("plan", spec)
            self.assertEqual(plan["total_ordinary_grid_points"], 3)
            frozen = search("freeze", {"spec": spec, "inputs": files})
            key = next(iter(frozen["manifest"]["plan"]["runs"]))
            grid = search("grid", frozen, "--run", key)["points"]
            self.assertEqual(len(grid), 3)
            self.assertEqual(len({point["point_id"] for point in grid}), 3)
            receipts = [{
                "run_key": key, "native_job_id": "isolated-grid-" + str(index), "method": "ordinary_grid",
                "state": "completed", "admitted": True, "input_hashes": hashes, "evidence_verified": True,
                "evidence_scope": "training", "parameters": [point["parameters"]],
                "trade_path_hashes": ["1" * 64],
            } for index, point in enumerate(grid)]
            report = search("reconcile", {"frozen": frozen, "receipts": [*receipts, receipts[0]]})
            self.assertEqual(report["summary"]["actual_ordinary_backtests"], 3)
            self.assertEqual(report["summary"]["actual_hyperopt_epochs"], 0)
            self.assertEqual(report["summary"]["distinct_trade_paths"], 1)
            self.assertFalse((root / ".fse").exists())
