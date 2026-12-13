"""Regression tests for analysis receipts and rejected callback responses."""

import hashlib
import sqlite3
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from test_research import task

from fse.analysis_runner import collect_analysis, prepare_analysis, start_analysis
from fse.dispatch import workspace_hash
from fse.execution import _read_remote_progress, enqueue_native, run_backtest
from fse.native import prepare_workspace, start_worker
from fse.project import Project
from fse.spec import Spec, ValidationError, digest, encode_json, parse_json
from fse.store import LEASE_SECONDS, Store, StoreError
from fse.worker import WorkerSettings, work_once


class _CompletedProcess:
    def __init__(self, code):
        self.pid = 0
        self.code = code

    def wait(self):
        return self.code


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

    def test_remote_receipt_transport_failure_is_persisted_and_retryable(self):
        job = self.submit("remote-receipt")
        runner = [self.binary, "adapter"]
        with patch("fse.execution._remote_worker", return_value=_CompletedProcess(0)) as remote:
            first = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
            self.assertTrue(first["receipt_pending"])
            remote.return_value = _CompletedProcess(10)
            second = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual(remote.call_args.args[2], "collect")
        self.assertEqual(second["state"], "claimed")
        self.assertEqual(second["execution"]["phase"], "receipt_collection")
        self.assertEqual(second["execution"]["status"], "retry_wait")
        self.assertTrue(second["execution"]["retryable"])
        self.assertEqual(self.store.job(job["job_id"])["state"], "claimed")
        reopened = Store(Project.load(self.root))
        self.assertEqual(reopened.result(job["job_id"])["execution"], second["execution"])

    def test_reconciliation_keeps_progress_and_blocks_corrupt_data(self):
        job = self.submit("remote-reconcile-data")
        job_id = job["job_id"]
        options = dict(profile=self.profile, runner=[self.binary, "adapter"], runner_reconciles=True)
        with patch("fse.execution._remote_worker", return_value=_CompletedProcess(0)) as remote:
            run_backtest(self.store, job_id, self.binary, **options)
            path = self.store.project.work_path(job_id) / ".fse-progress.json"
            path.write_text(encode_json({
                "schema_version": 1, "job_id": job_id, "input_sha256": job["input_sha256"],
                "phase": "native_execution", "status": "running", "epochs": 8, "total": 20,
            }), encoding="ascii")
            live = run_backtest(self.store, job_id, self.binary, **options)
            self.assertEqual(remote.call_args.args[2], "reconcile")
            self.assertEqual(live["execution"]["phase"], "native_execution")
            self.assertEqual(live["execution"]["epochs"], 8)
            remote.return_value = _CompletedProcess(65)
            result = run_backtest(self.store, job_id, self.binary, **options)
            self.assertEqual(result["execution"]["failure"], "receipt_invalid")
            self.assertEqual(result["execution"]["status"], "blocked")
            remote.reset_mock()
            run_backtest(self.store, job_id, self.binary, **options)
            remote.assert_not_called()

    def test_remote_receipt_rejection_blocks_without_releasing_claim(self):
        job = self.submit("remote-receipt-rejected")
        following = self.submit("remote-following")
        runner = [self.binary, "adapter"]
        process = _CompletedProcess
        with patch("fse.execution._remote_worker", side_effect=[process(0), process(20)]):
            run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
            result = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
            self.assertEqual(result["state"], "claimed")
            self.assertEqual(result["execution"]["status"], "blocked")
            self.assertEqual(result["execution"]["failure"], "receipt_rejected")
            self.assertEqual(result["execution"]["failure_history"][-1]["failure"], "receipt_rejected")
            self.assertTrue(result["work_retained"])
            blocked = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual(blocked["execution"]["status"], "blocked")
        self.assertNotEqual(following["job_id"], job["job_id"])
        self.assertEqual(self.store.next_queued(self.profile), job["job_id"])
        with patch("fse.execution._remote_worker") as remote:
            held = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        remote.assert_not_called()
        self.assertEqual(held["execution"]["status"], "blocked")

        work = self.store.project.work_path(job["job_id"])
        (work / ".fse-receipt-ready.json").write_text(encode_json({
            "schema_version": 1, "job_id": job["job_id"], "input_sha256": job["input_sha256"],
        }), encoding="ascii")
        with patch("fse.execution._remote_worker", return_value=process(0)) as remote:
            resumed = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual(remote.call_args.args[2], "collect")
        self.assertTrue(resumed["receipt_pending"])
        self.assertNotEqual(resumed["execution"]["status"], "blocked")

    def test_retry_exhaustion_blocks_collection_and_retains_claim(self):
        job = self.submit("remote-retry-exhausted")
        runner = [self.binary, "adapter"]
        process = _CompletedProcess
        binding = (workspace_hash(self.store.project), digest(encode_json([self.binary, runner, False])))
        self.store.claim_queued(job["job_id"], job["input_sha256"], self.profile, dispatch=binding)
        work = self.store.project.work_path(job["job_id"])
        work.mkdir(parents=True)
        (work / "request.json").write_text("{}", encoding="ascii")
        (work / ".fse-transport-launch").write_text("transport", encoding="ascii")
        progress = {"phase": "receipt_collection", "status": "retry_wait", "failure": "receipt_unavailable",
                    "retryable": True, "attempt": 3, "retry_after_epoch": 0,
                    "updated_at": "2026-12-13T00:00:00+00:00"}
        self.store.update_job_progress(job["job_id"], job["input_sha256"], progress)
        with patch("fse.execution._remote_worker", return_value=process(10)):
            result = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual(result["state"], "claimed")
        self.assertEqual(result["execution"]["status"], "blocked")
        self.assertEqual(result["execution"]["failure"], "receipt_retry_exhausted")
        self.assertTrue(result["work_retained"])

    def test_job_bound_progress_receipt_ready_clears_collection_block(self):
        job = self.submit("remote-progress-clear")
        runner = [self.binary, "adapter"]
        process = _CompletedProcess
        with patch("fse.execution._remote_worker", side_effect=[process(0), process(20)]):
            run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
            blocked = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        progress_path = self.store.project.work_path(job["job_id"]) / ".fse-progress.json"
        recovery = parse_json(progress_path.read_bytes())
        recovery["status"] = "receipt_ready"
        progress_path.write_text(encode_json(recovery), encoding="ascii")
        with patch("fse.execution._remote_worker", return_value=process(0)) as remote:
            resumed = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual(remote.call_args.args[2], "collect")
        self.assertEqual(blocked["execution"]["status"], "blocked")
        self.assertEqual(resumed["state"], "claimed")

    def test_schema_six_postgres_compatible_read_then_init_migrates_progress_table(self):
        job = self.submit("schema-six-progress")
        database = sqlite3.connect(self.store.project.sqlite_path())
        try:
            with database:
                database.execute("UPDATE fse_projects SET schema_version=6")
                database.execute("DROP TABLE fse_job_progress")
        finally:
            database.close()
        old_store = Store(Project.load(self.root))
        config_path = old_store.project.root / old_store.project.config
        config_before = config_path.read_bytes()
        self.assertIsNone(old_store.job_progress(job["job_id"]))
        self.assertEqual(old_store.result(job["job_id"])["state"], "queued")
        old_store.initialize()
        self.assertEqual(old_store.health()["schema_version"], 7)
        self.assertEqual(old_store.result(job["job_id"])["state"], "queued")
        self.assertEqual(config_path.read_bytes(), config_before)

    def test_identity_bound_progress_counters_and_history_are_persisted(self):
        job = self.submit("remote-progress-counters")
        runner = [self.binary, "adapter"]
        process = _CompletedProcess
        with patch("fse.execution._remote_worker", return_value=process(0)):
            run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        work = self.store.project.work_path(job["job_id"])
        progress_path = work / ".fse-progress.json"
        progress_path.write_text(encode_json({
            "schema_version": 1, "job_id": job["job_id"], "input_sha256": job["input_sha256"],
            "phase": "native_execution", "status": "running", "epochs": 12, "total": 50,
            "workers": 4, "cpu_pct": 73.5, "memory_mb": 2048.25, "eta_seconds": 900,
        }), encoding="ascii")
        with patch("fse.execution._remote_worker", return_value=process(10)):
            result = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual(_read_remote_progress(progress_path, job["job_id"], job["input_sha256"])["epochs"], 12)
        self.assertEqual(result["execution"]["workers"], 4)
        self.assertEqual(result["execution"]["cpu_pct"], Decimal("73.5"))
        with self.assertRaisesRegex(ValidationError, "malformed"):
            _read_remote_progress(progress_path, job["job_id"], "0" * 64)

    def test_unaccepted_remote_submit_retries_same_claim_after_backoff(self):
        job = self.submit("remote-submit-retry")
        runner = [self.binary, "adapter"]
        process = _CompletedProcess
        with patch("fse.execution._remote_worker", side_effect=[process(10), process(0)]) as remote, \
                patch("fse.execution.time.time", side_effect=[1000, 1031]):
            first = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
            self.assertTrue(first["execution"]["retryable"])
            second = run_backtest(self.store, job["job_id"], self.binary, profile=self.profile, runner=runner)
        self.assertEqual([call.args[2] for call in remote.call_args_list], ["start", "start"])
        self.assertEqual(second["state"], "claimed")
        self.assertTrue(second["receipt_pending"])
        self.assertEqual(self.store.job(job["job_id"])["state"], "claimed")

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
