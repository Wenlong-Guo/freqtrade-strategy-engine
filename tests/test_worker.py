"""Regression tests for analysis receipts and rejected callback responses."""

import hashlib
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_research import task

from fse.analysis_runner import collect_analysis, prepare_analysis, start_analysis
from fse.dispatch import workspace_hash
from fse.execution import enqueue_native, run_backtest
from fse.native import prepare_workspace, start_worker
from fse.project import Project
from fse.spec import Spec, ValidationError, digest, encode_json
from fse.store import LEASE_SECONDS, Store, StoreError
from fse.worker import WorkerSettings, work_once


class AnalysisReceiptTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.work = Path(temporary).resolve()
        self.job = {"job_id": "fixture-job", "input_sha256": "a" * 64, "spec": {"hypothesis": "Test the callback"}}
        self.result = {"result_sha256": "b" * 64, "native": {"kind": "backtest", "internal_detail": "private fixture"}}
        self.attempt = "6704f83e-f9ff-4527-a186-f56db832527b"

    def callback(self, script):
        argv = [sys.executable, "-c", script]
        recipe = {"argv": argv, "timeout_seconds": 5}
        self.recipe_sha = digest(encode_json(recipe))
        prepare_analysis(self.work, self.job, self.result, argv, 5, self.attempt)
        self.assertIsNone(collect_analysis(self.work, self.job, self.result, self.attempt, self.recipe_sha))
        start_analysis(self.work).wait(timeout=12)
        return collect_analysis(self.work, self.job, self.result, self.attempt, self.recipe_sha)

    def test_recover_exact_analysis_and_reject_a_different_attachment(self):
        outcome = self.callback(
            "import json, sys\n"
            "request = json.load(sys.stdin)\n"
            "assert 'internal_detail' not in request['native']\n"
            "report = {key: request[key] for key in ('input_sha256', 'result_sha256')}\n"
            "print(json.dumps(dict(report, summary='Observed', findings={'count': 2})))\n"
        )
        self.assertIsNone(outcome.failure)
        self.assertEqual(outcome.report["findings"], {"count": 2})
        with self.assertRaisesRegex(ValidationError, "claimed input, result, and recipe"):
            collect_analysis(self.work, self.job, self.result, "other-attempt", self.recipe_sha)
        with self.assertRaisesRegex(ValidationError, "claimed input, result, and recipe"):
            collect_analysis(self.work, self.job, self.result, self.attempt, "c" * 64)

    def test_reject_report_with_forged_binding(self):
        outcome = self.callback("print('{}')")
        self.assertEqual(outcome.failure, "invalid_response")
        self.assertIsNone(outcome.report)

    def test_bound_subprocess_output(self):
        outcome = self.callback("print('x' * 300_000)")
        self.assertEqual(outcome.failure, "response_too_large")
        self.assertIsNone(outcome.report)


class DispatchRecoveryTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.store = Store(Project.create(root, None, "sqlite"))
        self.store.initialize()
        self.root = root
        self.binary = str(Path(sys.executable).resolve())
        self.profile = "worker"

    def submit(self, name):
        inputs = {"candidate.py": ("strategy", b"class Candidate: pass"),
                  "config.json": ("config", b'{"dry_run":true}'),
                  "data/candles.json": ("data", b"[]")}
        for name_path, (_, raw) in inputs.items():
            path = self.root / name_path
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(raw)
        document = task(
            task=name,
            candidate={"version": "preview", "entrypoint": "Candidate", "parameters": {}},
            execution={"kind": "backtest", "engine": "freqtrade", "options": {"data_dir": "data"}},
            inputs=[{"path": path, "role": role} for path, (role, _) in inputs.items()],
        )
        job = self.store.prepare(Spec.freeze(encode_json(document).encode("ascii"), self.root))
        enqueue_native(self.store, job["job_id"], self.profile)
        return job

    def test_native_claim_with_no_workspace_recovers_once(self):
        job = self.submit("queued-a")
        job_id, sha = job["job_id"], job["input_sha256"]
        binding = (workspace_hash(self.store.project), digest(encode_json([self.binary, None, False])))
        self.assertTrue(self.store.claim_queued(job_id, sha, self.profile, dispatch=binding))
        self.assertFalse(self.store.project.work_path(job_id).exists())
        (self.root / "data/candles.json").unlink()
        with self.store.dispatch_guard(job_id, "native", ("a" * 64, binding[1]), first=False) as launch:
            self.assertIsNone(launch)
        with patch("fse.execution.start_worker", wraps=start_worker) as launch:
            first = run_backtest(self.store, job_id, self.binary, profile=self.profile)
            same = run_backtest(self.store, job_id, self.binary, profile=self.profile)
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(first["result_sha256"], same["result_sha256"])
        self.assertEqual(first["state"], "failed")
        self.assertIn("verify the Freqtrade version", first["native"]["error"])

    def test_known_native_launcher_failure_releases_queue(self):
        job = self.submit("queued-a")
        following = self.submit("queued-b")
        with patch("fse.execution.start_worker", side_effect=OSError("private detail")):
            result = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile)
        self.assertEqual(result["native"]["error"], "launcher_failed")
        self.assertNotIn("private detail", encode_json(result))
        self.assertEqual(self.store.next_queued(self.profile), following["job_id"])

    def test_lost_native_process_expires_once_and_keeps_partial_evidence(self):
        job = self.submit("queued-a")
        following = self.submit("queued-b")
        job_id, sha = job["job_id"], job["input_sha256"]
        binding = (workspace_hash(self.store.project), digest(encode_json([self.binary, None, False])))
        self.store.claim_queued(job_id, sha, self.profile, dispatch=binding)
        work = self.store.project.work_path(job_id)
        (work / "out").mkdir(parents=True)
        (work / "out" / "freqtrade.log").write_bytes(b"Original partial log")
        (work / "out" / ".fse-launch").write_text("started:1234", encoding="ascii")
        with patch("fse.store._lease_now", return_value=100), \
                self.store.dispatch_guard(job_id, "native", binding, first=False) as confirm:
            assert confirm is not None
            confirm(1234)
        with patch("fse.store._lease_now", return_value=101 + LEASE_SECONDS), \
                patch("fse.process_scope.tree_alive", return_value=True):
            self.assertTrue(run_backtest(self.store, job_id, self.binary, profile=self.profile)["receipt_pending"])
        with patch("fse.store._lease_now", return_value=102 + 2 * LEASE_SECONDS), \
                patch("fse.process_scope.tree_alive", return_value=False), ThreadPoolExecutor(max_workers=2) as pool:
            recovered = list(pool.map(lambda _: run_backtest(self.store, job_id, self.binary, profile=self.profile),
                                      range(2)))
        self.assertEqual({row["native"]["error"] for row in recovered}, {"worker_interrupted"})
        self.assertEqual(len({row["result_sha256"] for row in recovered}), 1)
        self.assertEqual(self.store.next_queued(self.profile), following["job_id"])
        recovered_files = {row["path"]: data for row, data in self.store.evidence(job_id)}
        self.assertEqual(recovered_files["result/freqtrade.log"], b"Original partial log")
        with self.assertRaisesRegex(StoreError, "different result"):
            self.store.finish_backtest(job_id, sha, True, {"exit_code": 0}, {"result/late.zip": b"late"})

    def test_lost_analysis_attempt_expires_without_rerun(self):
        job = self.submit("queued-a")
        job_id, sha = job["job_id"], job["input_sha256"]
        self.store.claim_queued(job_id, sha, self.profile)
        saved = self.store.finish_backtest(job_id, sha, True, {"kind": "backtest"}, {"result/native.log": b"proof"})
        settings = {"argv": [self.binary], "timeout_seconds": 5}
        binding = (workspace_hash(self.store.project), digest(encode_json(settings)))
        attempt = self.store.claim_auto_analysis(job_id, self.profile, binding[1], workspace_sha256=binding[0])
        attempt_id = attempt["attempt_id"]
        with patch("fse.store._lease_now", return_value=100), \
                self.store.dispatch_guard(job_id, "analysis", binding, first=False) as confirm:
            assert confirm is not None
            confirm(1234)
        with patch("fse.store._lease_now", return_value=101 + LEASE_SECONDS), \
                patch("fse.process_scope.tree_alive", return_value=False), patch("fse.analysis_runner.start_analysis") as start:
            worker = WorkerSettings(self.profile, None, settings)
            outcome = work_once(self.store, worker, native=False)["analysis"]
            self.assertNotIn("analysis", work_once(self.store, worker, native=False))
        start.assert_not_called()
        self.assertEqual(outcome["analysis_failure"], "worker_interrupted")
        with self.assertRaisesRegex(StoreError, "different automatic analysis outcome"):
            self.store.finish_auto_analysis(job_id, attempt_id, failure=None, report={
                "input_sha256": sha, "result_sha256": saved["result_sha256"], "summary": "Late", "findings": {},
            })

    def test_schema_three_claim_can_collect_preexisting_terminal_after_upgrade(self):
        job = self.submit("queued-a")
        job_id, sha = job["job_id"], job["input_sha256"]
        database = sqlite3.connect(self.store.project.sqlite_path())
        try:
            with database:
                database.execute("UPDATE fse_projects SET schema_version=3")
                database.execute("DROP TABLE fse_leases")
                database.execute("DROP TABLE fse_dispatch")
        finally:
            database.close()
        self.store.claim_queued(job_id, sha, self.profile)
        saved = self.store.job(job_id, include_spec=True)
        files = {row["path"].removeprefix("inputs/"): raw for row, raw in self.store.evidence(job_id)}
        work = self.store.project.work_path(job_id)
        work.mkdir(parents=True)
        prepare_workspace(work, saved["spec"], files, job_id, sha, self.binary)
        raw = b"Receipt from the previous store"
        (work / "out" / "freqtrade.log").write_bytes(raw)
        terminal = {"schema_version": 1, "job_id": job_id, "input_sha256": sha, "state": "failed", "exit_code": 1,
                    "artifacts": {"freqtrade.log": hashlib.sha256(raw).hexdigest()}}
        (work / "out" / "terminal.json").write_text(encode_json(terminal), encoding="ascii")
        cursor = self.store.events()["next_cursor"]
        self.store.initialize()
        with patch("fse.execution.start_worker") as start:
            result = run_backtest(self.store, job_id, self.binary, profile=self.profile)
        start.assert_not_called()
        self.assertEqual(result["input_sha256"], sha)
        self.assertEqual([row["kind"] for row in self.store.events(after=cursor)["events"]], ["job.failed"])
        evidence = {item["path"]: data for item, data in self.store.evidence(job_id)}
        self.assertEqual(evidence["result/freqtrade.log"], raw)

    def test_analysis_claim_with_no_workspace_recovers_and_checks_recipe(self):
        job = self.submit("queued-a")
        job_id, sha = job["job_id"], job["input_sha256"]
        self.store.claim_queued(job_id, sha, self.profile)
        self.store.finish_backtest(job_id, sha, True, {"kind": "backtest"}, {"result/native.log": b"proof"})
        script = ("import json,sys; j=json.load(sys.stdin); "
                  "print(json.dumps(dict(input_sha256=j['input_sha256'], result_sha256=j['result_sha256'], "
                  "summary='resume',findings={})))")
        analysis = {"argv": [self.binary, "-c", script], "timeout_seconds": 5}
        recipe = digest(encode_json(analysis))
        attempt = self.store.claim_auto_analysis(job_id, self.profile, recipe,
                                                 workspace_sha256=workspace_hash(self.store.project))
        with self.assertRaisesRegex(ValidationError, "claimed analysis recipe"):
            self.store.claim_auto_analysis(job_id, self.profile, "a" * 64)
        with patch("fse.analysis_runner.start_analysis", wraps=start_analysis) as launch:
            worker = WorkerSettings(self.profile, None, analysis)
            outcome = work_once(self.store, worker, native=False)
            self.assertNotIn("analysis", work_once(self.store, worker, native=False))
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(outcome["analysis"]["analysis_state"], "completed")
        self.assertEqual(self.store.result(job_id)["automatic_analysis"]["attempt_id"], attempt["attempt_id"])
