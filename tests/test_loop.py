"""Public CLI acceptance tests for isolated, externally anchored research loops."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import fse


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "loop" / "synthetic-project"
FSE_PARENT = Path(fse.__file__).resolve().parents[1]
TASK = "external-research"
ORIGINAL = "candidate-alpha"
FOLLOWUP = "candidate-beta"


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class LoopAcceptanceTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix="fse-loop-acceptance-")
        self.addCleanup(scratch.cleanup)
        self.project = Path(scratch.name).resolve() / "project"
        shutil.copytree(FIXTURE, self.project)
        self.source = self.project / "fixture"
        self.python = sys.executable
        self.env = os.environ.copy()
        if FSE_PARENT == ROOT / "src":
            self.env["PYTHONPATH"] = str(FSE_PARENT)
        self.env["PYTHONDONTWRITEBYTECODE"] = "1"
        self.command("init")
        self.configure_worker()

    def command(self, *args: str, check: bool = True) -> dict:
        completed = subprocess.run(
            [self.python, "-m", "fse.cli", "--project", str(self.project), *args],
            cwd=self.project.parent, env=self.env, capture_output=True, text=True, timeout=40, check=False,
        )
        if check:
            self.assertEqual(completed.returncode, 0, completed.stderr)
        if completed.returncode:
            return {"stderr": completed.stderr, "returncode": completed.returncode}
        return json.loads(completed.stdout)

    def callback(self, script, *, project_relative=False):
        program, path = self.python, self.source / script
        if project_relative:
            path = path.relative_to(self.project)
            try:
                program = os.path.relpath(self.python, self.project)
            except ValueError:
                pass  # Windows may locate Python on another drive.
        if FSE_PARENT == ROOT / "src":
            bootstrap = (
                "import runpy,sys;sys.path.insert(0," + repr(str(FSE_PARENT)) + ");"
                "sys.argv=sys.argv[1:];runpy.run_path(sys.argv[0],run_name='__main__')"
            )
            return [program, "-c", bootstrap, str(path)]
        return [program, str(path)]

    def configure_worker(self, *, profile="loop-test", analysis=None, timeout_seconds=10):
        policy = {
            "use_analysis": analysis is not None,
            "control_min_trades": 20,
            "acceptance_min_trades": 15,
            "next_candidate": {"version": FOLLOWUP, "entrypoint": "Candidate", "parameters": {}},
            "job": {
                "execution": {"kind": "backtest", "engine": "freqtrade",
                              "options": {"timerange": "20240101-20240201", "fee": 0.001}},
                "inputs": [
                    {"role": "strategy", "path": "fixture/strategies/Candidate.py"},
                    {"role": "config", "path": "fixture/config.json"},
                    {"role": "data", "path": "fixture/data/market.json"},
                ],
            },
        }
        policy_path = self.source / "decision-policy.json"
        policy_path.write_text(json.dumps(policy), encoding="utf-8")
        settings = {
            "profile": profile,
            "freqtrade_executable": self.python,
            "analysis": analysis,
            "native_runner": self.callback("native_executor.py"),
            "continuation": {
                "argv": [*self.callback("continuation.py", project_relative=True), str(policy_path.relative_to(self.project))],
                "timeout_seconds": timeout_seconds,
                "require_analysis": analysis is not None,
            },
        }
        path = self.project / ".fse" / "worker.json"
        path.write_text(json.dumps(settings), encoding="utf-8")

    def start_input(self, *, jobs: int = 3, new_candidates: int = 1):
        plan = {"schema_version": 1, "task": TASK, "version": ORIGINAL,
                "purpose": "synthetic historical fee comparison"}
        (self.source / "plan.json").write_text(json.dumps(plan, sort_keys=True), encoding="utf-8")
        refs = []
        for index, fee in enumerate((0.001, 0.002), start=1):
            job_id = f"synthetic-fee-{index:04d}"
            input_sha = sha256(f"synthetic frozen inputs {index}".encode())
            receipt = {
                "schema_version": 1, "job_id": job_id, "input_sha256": input_sha,
                "state": "completed", "fee": fee, "exit_code": 0, "native_exit_code": 0,
                "freqtrade_version": "2026.10", "artifacts": {},
            }
            result = {
                "schema_version": 1, "job_id": job_id, "input_sha256": input_sha,
                "state": "completed", "validated": True, "result_sha256": sha256(f"result {index}".encode()),
                "native": {"kind": "backtest", "options": {"fee": fee},
                           "statistics": {"total_trades": 12 + index, "profit_total": 0.02 - fee}},
            }
            receipt_path = self.source / f"historical/{job_id}.receipt.json"
            result_path = self.source / f"historical/{job_id}.result.json"
            receipt_path.parent.mkdir(exist_ok=True)
            receipt_path.write_text(json.dumps(receipt, sort_keys=True), encoding="utf-8")
            result["receipt_sha256"] = sha256(receipt_path.read_bytes())
            result_path.write_text(json.dumps(result, sort_keys=True), encoding="utf-8")
            refs.append({"job_id": job_id, "input_sha256": input_sha,
                         "receipt": {"path": receipt_path.relative_to(self.project).as_posix(),
                                     "sha256": sha256(receipt_path.read_bytes())},
                         "result": {"path": result_path.relative_to(self.project).as_posix(),
                                    "sha256": sha256(result_path.read_bytes())},
                         "analysis": None})
        plan_path = self.source / "plan.json"
        verdict_path = self.source / "verdict.json"
        verdict_path.write_text(json.dumps({"status": "controls_required"}, sort_keys=True), encoding="utf-8")
        start = {
            "schema_version": 1, "task": TASK, "version": ORIGINAL,
            "budget": {"jobs": jobs, "hyperopt_epochs": 0, "new_candidates": new_candidates},
            "external": {
                "provider": "synthetic-fixture", "task_id": "legacy-synthetic-study",
                "version": ORIGINAL,
                "plan": {"path": plan_path.relative_to(self.project).as_posix(),
                         "sha256": sha256(plan_path.read_bytes())},
                "jobs": refs,
                "verdict": {"status": "controls_required", "reference": {
                    "path": verdict_path.relative_to(self.project).as_posix(),
                    "sha256": sha256(verdict_path.read_bytes())}},
            },
            "contract": {
                "schema_version": 1, "task": TASK,
                "goal": "Keep the baseline version when fee controls pass; test one candidate after rejection.",
                "baseline": {"version": ORIGINAL, "sha256": sha256(b"synthetic baseline")},
                "scope": {"include": ["fee sensitivity"], "exclude": ["live execution"]},
                "constraints": {"data": "synthetic only"},
                "gates": [{"metric": "total_trades", "source": "freqtrade_closed_trades",
                           "unit": "count", "op": ">=", "threshold": 1}],
                "loop": {"max_iterations": 4},
            },
            "candidate": {"version": ORIGINAL, "entrypoint": "Candidate", "parameters": {}},
            "hypothesis": "Fee controls keep the current candidate until the evidence supports a new hypothesis.",
        }
        path = self.source / "start.json"
        path.write_text(json.dumps(start, sort_keys=True), encoding="utf-8")
        return path

    def run_worker(self, *flags):
        return self.command("worker", *flags)

    def wait_for_polling_worker(self, task):
        with subprocess.Popen(
            [self.python, "-m", "fse.cli", "--project", str(self.project), "worker", "--poll-interval", "1"],
            cwd=self.project.parent, env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        ) as process:
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and process.poll() is None:
                    status = self.command("loop", "status", "--task", task)
                    if status["state"] != "active":
                        return status
                    time.sleep(0.25)
            finally:
                if process.poll() is None:
                    process.terminate()
                _, diagnostics = process.communicate(timeout=5)
        self.fail(f"The polling worker did not finish {task}: {diagnostics}")

    def test_external_controls_rejection_candidate_restart_and_formal_pass(self):
        input_path = self.start_input()
        self.assertTrue(self.command("loop", "preflight", "--file", str(input_path))["verified"])
        started = self.command("loop", "start", "--file", str(input_path))
        self.assertEqual(started["profile"], "loop-test")
        self.assertEqual(started["candidate"]["version"], ORIGINAL)
        self.assertEqual(len(started["source"]["jobs"]), 2)

        # Two simultaneous recoveries of the same continuation claim persist one decision.
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: self.run_worker("--continuation-only"), range(2)))
        status = self.command("loop", "status", "--task", TASK)
        self.assertEqual(status["phase"], "decision_saved")
        history = self.command("loop", "history", "--task", TASK)["decisions"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["decision"]["action"], "controls")
        self.assertEqual(history[0]["decision"]["verdict"], "controls_required")
        self.assertIn("4 legal search points", history[0]["decision"]["reason"])
        self.assertEqual(history[0]["decision"]["candidate"]["version"], ORIGINAL)
        source = self.source / "strategies" / "Candidate.py"
        source.write_bytes(source.read_bytes() + b"\n# Source changed after decision; staged input must be reused.\n")

        # A fresh worker process admits the saved job once; a repeated scan cannot double charge it.
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _: self.run_worker("--continuation-only"), range(2)))
        status = self.command("loop", "status", "--task", TASK)
        self.assertEqual(status["spent"], {"jobs": 1, "hyperopt_epochs": 0, "new_candidates": 0})
        self.assertEqual(len(status["jobs"]), 1)
        job_id = status["jobs"][0]["job_id"]
        events = self.command("status", "--events", "--limit", "100")["events"]
        relevant = [event["kind"] for event in events if event["job_id"] == job_id]
        self.assertEqual(relevant.count("job.prepared"), 1)
        self.assertEqual(relevant.count("job.queued"), 1)
        with ThreadPoolExecutor(max_workers=2) as pool:
            native_runs = list(pool.map(lambda _: self.run_worker(), range(2)))
        status = self.command("loop", "status", "--task", TASK)
        # A slower worker may already have admitted the saved successor. Verify the original by ID.
        self.assertTrue(any(run.get("native", {}).get("job_id") == job_id
                            and run["native"]["state"] == "completed" for run in native_runs), native_runs)
        events = self.command("status", "--events", "--limit", "100")["events"]
        completed = [event for event in events if event["job_id"] == job_id and event["kind"] == "job.completed"]
        self.assertEqual(len(completed), 1)
        if status["phase"] == "decision_saved":
            self.assertEqual([(j["job_id"], j["state"]) for j in status["jobs"]], [(job_id, "completed")])
            self.assertEqual(status["spent"], {"jobs": 1, "hyperopt_epochs": 0, "new_candidates": 0})
            self.run_worker("--continuation-only")
            status = self.command("loop", "status", "--task", TASK)
        self.assertEqual(status["phase"], "awaiting_native")
        self.assertEqual([job["state"] for job in status["jobs"]], ["queued"])
        self.assertNotEqual(status["jobs"][0]["job_id"], job_id)
        self.assertEqual(status["spent"], {"jobs": 2, "hyperopt_epochs": 0, "new_candidates": 1})
        self.assertEqual(status["candidate"]["version"], FOLLOWUP)
        history = self.command("loop", "history", "--task", TASK)["decisions"]
        self.assertEqual(history[1]["decision"]["verdict"], "rejected")
        self.assertEqual(history[1]["decision"]["candidate"]["version"], FOLLOWUP)
        self.assertIn("18 trades", history[1]["decision"]["hypothesis"])

        self.assertEqual(self.command("loop", "pause", "--task", TASK, "--reason", "fixture pause")["state"], "paused")
        self.assertNotIn("native", self.run_worker("--native-only"))
        self.assertEqual(self.command("loop", "resume", "--task", TASK)["state"], "active")
        final = self.wait_for_polling_worker(TASK)
        self.assertEqual(final["state"], "completed")
        self.assertEqual([job["state"] for job in final["jobs"]], ["completed"])
        self.assertEqual(final["spent"], {"jobs": 2, "hyperopt_epochs": 0, "new_candidates": 1})
        self.assertEqual(self.command("loop", "start", "--file", str(input_path))["state"], "completed")
        history = self.command("loop", "history", "--task", TASK)["decisions"]
        self.assertEqual(history[-1]["decision"]["verdict"], "pass")

    def test_failed_callback_reuses_exact_completed_job_once(self):
        self.command("loop", "start", "--file", str(self.start_input()))
        for _ in range(2):
            self.run_worker("--continuation-only")
        self.run_worker("--native-only")
        script = self.source / "continuation.py"
        original = script.read_bytes()
        script.write_text("raise SystemExit(1)\n", encoding="utf-8")
        self.run_worker("--continuation-only")
        paused = self.command("loop", "status", "--task", TASK)
        self.assertEqual(paused["pause_origin"], "fault")
        self.assertEqual(paused["fault_code"], "command_failed")
        self.assertNotEqual(self.command("loop", "resume", "--task", TASK, check=False)["returncode"], 0)
        self.assertEqual([job["state"] for job in paused["jobs"]], ["completed"])
        script.write_bytes(original)
        args = ("loop", "reconcile", "--task", TASK, "--expected-revision", str(paused["revision"]),
                "--expected-request-sha256", paused["fault_request_sha256"])
        active = self.command(*args)
        self.assertEqual(active["phase"], "awaiting_decision")
        self.assertEqual(active["spent"], paused["spent"])
        self.assertEqual(active["jobs"], paused["jobs"])
        self.assertNotEqual(self.command(*args, check=False)["returncode"], 0)
        self.run_worker("--continuation-only")
        saved = self.command("loop", "status", "--task", TASK)
        self.assertEqual(saved["phase"], "decision_saved")
        self.assertEqual(saved["decision"]["request_sha256"], paused["fault_request_sha256"])
        self.assertEqual(saved["spent"], paused["spent"])

    def test_deferred_continuation_waits_for_verified_reconcile(self):
        self.command("loop", "start", "--file", str(self.start_input()))
        script = self.source / "continuation.py"
        calls = self.source / "continuation-calls.txt"
        script.write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "request = json.load(sys.stdin)\n"
            f"calls = Path({str(calls)!r})\n"
            "count = int(calls.read_text() if calls.exists() else '0') + 1\n"
            "calls.write_text(str(count))\n"
            "if count == 1:\n"
            "    response = {'schema_version': 1, 'request_sha256': request['request_sha256'], "
            "'action': 'defer', 'verdict': 'awaiting_response', 'reason': 'Synthetic response is pending'}\n"
            "else:\n"
            "    response = {'schema_version': 1, 'request_sha256': request['request_sha256'], "
            "'action': 'complete', 'verdict': 'accepted', 'reason': 'Synthetic response received'}\n"
            "print(json.dumps(response, separators=(',', ':')))\n",
            encoding="utf-8",
        )

        self.run_worker("--continuation-only")
        deferred = self.command("loop", "status", "--task", TASK)
        self.assertEqual(deferred["phase"], "awaiting_response")
        self.assertEqual(deferred["state"], "active")
        request_sha = deferred["awaiting_request_sha256"]
        self.assertTrue(request_sha)
        self.assertEqual(calls.read_text(), "1")
        initial_history = self.command("loop", "history", "--task", TASK)["decisions"]
        self.assertEqual(initial_history, [])
        unchanged = {key: deferred[key] for key in ("step", "jobs", "spent")}

        self.run_worker("--continuation-only")
        ticked = self.command("loop", "status", "--task", TASK)
        self.assertEqual({key: ticked[key] for key in unchanged}, unchanged)
        self.assertEqual(ticked["awaiting_request_sha256"], request_sha)
        self.assertEqual(calls.read_text(), "1")
        self.assertEqual(self.command("loop", "history", "--task", TASK)["decisions"], initial_history)

        stale_revision = str(max(0, deferred["revision"] - 1))
        stale = self.command(
            "loop", "reconcile", "--task", TASK, "--expected-revision", stale_revision,
            "--expected-request-sha256", request_sha, check=False,
        )
        self.assertNotEqual(stale["returncode"], 0)
        wrong_sha = self.command(
            "loop", "reconcile", "--task", TASK, "--expected-revision", str(deferred["revision"]),
            "--expected-request-sha256", "0" * 64, check=False,
        )
        self.assertNotEqual(wrong_sha["returncode"], 0)
        paused = self.command("loop", "pause", "--task", TASK, "--reason", "Synthetic operator pause")
        blocked = self.command(
            "loop", "reconcile", "--task", TASK, "--expected-revision", str(paused["revision"]),
            "--expected-request-sha256", request_sha, check=False,
        )
        self.assertNotEqual(blocked["returncode"], 0)
        self.assertEqual(self.command("loop", "status", "--task", TASK)["state"], "paused")

        resumed = self.command("loop", "resume", "--task", TASK)
        self.assertEqual(resumed["phase"], "awaiting_response")
        self.assertEqual(resumed["awaiting_request_sha256"], request_sha)
        active = self.command(
            "loop", "reconcile", "--task", TASK, "--expected-revision", str(resumed["revision"]),
            "--expected-request-sha256", request_sha,
        )
        self.assertEqual(active["state"], "active")
        self.assertEqual(active["phase"], "awaiting_decision")
        self.assertIsNone(active["awaiting_request_sha256"])
        replay = self.command(
            "loop", "reconcile", "--task", TASK, "--expected-revision", str(active["revision"]),
            "--expected-request-sha256", request_sha, check=False,
        )
        self.assertNotEqual(replay["returncode"], 0)
        self.run_worker("--continuation-only")
        consumed = self.command("loop", "status", "--task", TASK)
        self.assertEqual(consumed["state"], "completed")
        self.assertEqual(calls.read_text(), "2")
        history = self.command("loop", "history", "--task", TASK)["decisions"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["decision"]["request_sha256"], request_sha)

    def test_timed_out_callback_has_fault_code_and_reconciles_only_with_original_request(self):
        self.configure_worker(timeout_seconds=2)
        self.command("loop", "start", "--file", str(self.start_input()))
        for _ in range(2):
            self.run_worker("--continuation-only")
        self.run_worker("--native-only")
        script = self.source / "continuation.py"
        original = script.read_bytes()
        script.write_text("import time\ntime.sleep(5)\n", encoding="utf-8")
        self.run_worker("--continuation-only")
        paused = self.command("loop", "status", "--task", TASK)
        self.assertEqual(paused["state"], "paused")
        self.assertEqual(paused["pause_origin"], "fault")
        self.assertEqual(paused["fault_code"], "timed_out")
        self.assertNotEqual(self.command("loop", "resume", "--task", TASK, check=False)["returncode"], 0)
        script.write_bytes(original)
        reconciled = self.command(
            "loop", "reconcile", "--task", TASK, "--expected-revision", str(paused["revision"]),
            "--expected-request-sha256", paused["fault_request_sha256"],
        )
        self.assertEqual(reconciled["state"], "active")
        self.assertEqual(reconciled["phase"], "awaiting_decision")
        self.run_worker("--continuation-only")
        saved = self.command("loop", "status", "--task", TASK)
        self.assertEqual(saved["phase"], "decision_saved")
        self.assertEqual(saved["decision"]["request_sha256"], paused["fault_request_sha256"])

    def test_external_fault_cannot_be_replayed_via_pause_or_after_evidence_changes(self):
        self.command("loop", "start", "--file", str(self.start_input()))
        script = self.source / "continuation.py"
        script.write_text("raise SystemExit(1)\n", encoding="utf-8")
        self.run_worker("--continuation-only")
        original = self.command("loop", "status", "--task", TASK)
        self.assertEqual(original["fault_code"], "command_failed")
        self.command("loop", "pause", "--task", TASK, "--reason", "operator")
        wait = self.command("loop", "resume", "--task", TASK)
        self.assertEqual(wait["phase"], "awaiting_response")
        self.assertEqual(wait["awaiting_request_sha256"], original["fault_request_sha256"])
        self.command("loop", "reconcile", "--task", TASK, "--expected-revision", str(wait["revision"]),
                     "--expected-request-sha256", wait["awaiting_request_sha256"])
        (self.source / "verdict.json").write_text("{}", encoding="utf-8")
        self.run_worker("--continuation-only")
        blocked = self.command("loop", "status", "--task", TASK)
        self.assertEqual(blocked["fault_code"], "verification_failed")
        self.assertEqual(blocked["spent"], original["spent"])
        self.assertEqual(self.command("loop", "history", "--task", TASK)["decisions"], [])

    def assert_invalid_defer_rejected(self, response_fields):
        self.command("loop", "start", "--file", str(self.start_input()))
        script = self.source / "continuation.py"
        script.write_text(
            "import json, sys\n"
            "request = json.load(sys.stdin)\n"
            "response = {'schema_version': 1, 'request_sha256': request['request_sha256'], "
            "'action': 'defer', 'verdict': 'awaiting_response', "
            "'reason': 'Synthetic invalid defer response'}\n"
            f"response.update({response_fields!r})\n"
            "print(json.dumps(response, separators=(',', ':')))\n",
            encoding="utf-8",
        )
        self.run_worker("--continuation-only")
        fault = self.command("loop", "status", "--task", TASK)
        self.assertEqual(fault["state"], "paused")
        self.assertEqual(fault["pause_origin"], "fault")
        self.assertEqual(fault["fault_code"], "invalid_response")
        self.assertNotEqual(fault.get("phase"), "awaiting_response")
        self.run_worker("--continuation-only")
        ticked = self.command("loop", "status", "--task", TASK)
        self.assertEqual(ticked["state"], "paused")
        self.assertEqual(ticked["revision"], fault["revision"])
        self.assertEqual(self.command("loop", "history", "--task", TASK)["decisions"], [])

    def test_defer_rejects_wrong_request_identity(self):
        self.assert_invalid_defer_rejected(
            {"request_sha256": "0" * 64, "verdict": "awaiting_response"}
        )

    def test_defer_rejects_wrong_verdict(self):
        self.assert_invalid_defer_rejected({"verdict": "rejected"})

    def test_requested_work_beyond_budget_exhausts_without_submission(self):
        input_path = self.start_input(jobs=0)
        self.command("loop", "start", "--file", str(input_path))
        self.run_worker("--continuation-only")
        status = self.command("loop", "status", "--task", TASK)
        self.assertEqual(status["state"], "budget_exhausted")
        self.assertEqual(status["spent"], {"jobs": 0, "hyperopt_epochs": 0, "new_candidates": 0})
        self.assertEqual(status["jobs"], [])

    def test_external_preflight_rejects_mismatched_metadata(self):
        start = json.loads(self.start_input().read_text(encoding="utf-8"))
        source = start["external"]
        path = self.source / "external.json"
        source["verdict"]["status"] = "rejected"
        path.write_text(json.dumps(source), encoding="utf-8")
        rejected = self.command("loop", "preflight", "--external", str(path), check=False)
        self.assertIn("does not match the referenced verdict", rejected["stderr"])

        source["verdict"]["status"] = "controls_required"
        ref = source["jobs"][0]["receipt"]
        receipt = self.project / ref["path"]
        receipt.write_bytes(b"another validly pinned file")
        ref["sha256"] = sha256(receipt.read_bytes())
        path.write_text(json.dumps(source), encoding="utf-8")
        rejected = self.command("loop", "preflight", "--external", str(path), check=False)
        self.assertIn("does not match the raw receipt", rejected["stderr"])

    def test_local_task_anchor_uses_public_job_identity(self):
        (self.source / "analyze.py").write_text(
            'import json, sys\nr = json.load(sys.stdin)\n'
            'print(json.dumps({"input_sha256": r["input_sha256"], "result_sha256": r["result_sha256"], '
            '"summary": "The portable analysis gate passed", "findings": {"passed": True}}))\n', encoding="utf-8",
        )
        self.configure_worker(profile="preview-alt", analysis={"argv": self.callback("analyze.py"), "timeout_seconds": 10})
        contract = {
            "schema_version": 1, "task": "portable-local",
            "goal": "Resume one synthetic local job using its frozen identity.",
            "baseline": {"version": "quota-base", "sha256": sha256(b"local synthetic baseline")},
            "scope": {"include": ["synthetic acceptance"], "exclude": ["external services"]},
            "constraints": {"data": "synthetic only"},
            "gates": [{"metric": "total_trades", "source": "freqtrade_closed_trades",
                       "unit": "count", "op": ">=", "threshold": 1}],
            "loop": {"max_iterations": 3},
        }
        spec = {
            **contract, "iteration": 1, "hypothesis": "Keep local fixture inputs fixed.",
            "candidate": {"version": "volume-canary-3", "entrypoint": "Candidate", "parameters": {}},
            "execution": {"kind": "backtest", "engine": "freqtrade",
                          "options": {"timerange": "20240101-20240201", "fee": 0.001}},
            "inputs": [
                {"role": "strategy", "path": "fixture/strategies/Candidate.py"},
                {"role": "config", "path": "fixture/config.json"},
                {"role": "data", "path": "fixture/data/market.json"},
            ],
        }
        spec_path = self.source / "local-job.json"
        spec_path.write_text(json.dumps(spec, sort_keys=True), encoding="utf-8")
        prepared = self.command("prepare", "--file", str(spec_path))
        start = {
            "schema_version": 1, "task": "portable-local", "version": "volume-canary-3",
            "budget": {"jobs": 2, "hyperopt_epochs": 0, "new_candidates": 1},
            "jobs": [{"job_id": prepared["job_id"], "input_sha256": prepared["input_sha256"]}],
        }
        input_path = self.source / "local-start.json"
        input_path.write_text(json.dumps(start, sort_keys=True), encoding="utf-8")
        self.assertTrue(self.command("loop", "preflight", "--file", str(input_path))["verified"])
        status = self.command("loop", "start", "--file", str(input_path))
        self.assertIsNone(status["source"])
        self.assertEqual(status["spent"], {"jobs": 1, "hyperopt_epochs": 0, "new_candidates": 0})
        self.assertEqual(status["jobs"][0]["job_id"], prepared["job_id"])
        self.assertEqual(status["jobs"][0]["state"], "queued")
        self.run_worker("--native-only")
        self.assertEqual(self.command("loop", "status", "--task", "portable-local")["phase"], "awaiting_analysis")
        self.run_worker("--continuation-only")
        archived = self.command("status", "--job", prepared["job_id"], "--result")
        self.assertEqual(archived["automatic_analysis"]["state"], "completed")
        self.assertEqual(self.command("loop", "status", "--task", "portable-local")["state"], "completed")


if __name__ == "__main__":
    unittest.main()
