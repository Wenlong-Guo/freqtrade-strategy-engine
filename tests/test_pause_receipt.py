"""A saved pause may close a failed callback without replaying the host."""

import hashlib
import io
import unittest
from unittest.mock import Mock, patch

from fse.cli import main
from fse.loop import loop_status, reconcile_fault, set_pause
from fse.spec import ValidationError, digest, encode_json


class PauseReceiptTest(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.settings = Mock(profile="example")
        self.live = dict(jobs=2, new_candidates=1, hyperopt_epochs=0)
        self.row = dict(task="example", revision=4, step=3, profile="example", recipe_sha256="recipe",
                        source=None, pending=None, claim=None, jobs=[{"job_id": "item"}],
                        state="paused", pause_origin="fault", fault_code="command_failed",
                        budget=self.live, spent=dict.fromkeys(self.live, 0), grants=[
                            dict(expires_at=10, hyperopt_epochs=8, spent=5),
                            dict(expires_at=20, hyperopt_epochs=4),
                            dict(expires_at=20, hyperopt_epochs=1)])
        for grant in self.row["grants"]:
            grant["grant_sha256"] = digest(encode_json({k: v for k, v in grant.items() if k != "spent"}))
        self.store.loop_get.return_value = self.row
        self.bind(5)
        for name, value in (("_recipe", "recipe"), ("loop_status", {}), ("_request", self.snapshot(0))):
            setattr(self, name, self.enterContext(patch("fse.loop." + name, return_value=value)))
        self.enterContext(patch("fse.loop.time.time", return_value=20))
        self.command = self.enterContext(patch("fse.loop._command", side_effect=AssertionError("host invoked")))

    def snapshot(self, amount, state="failed"):
        payload = dict(task="example", step=3, historical_verdict=None,
                       budget_remaining={**self.live, "hyperopt_epochs": amount},
                       evidence=[dict(job_id="item", state=state)])
        return {**payload, "request_sha256": digest(encode_json(payload))}

    def bind(self, amount):
        request = self.row["request"] = self.snapshot(amount)
        self.pin = request["request_sha256"]
        self.pause = dict(schema_version=1, action="pause", reason="review", verdict="pending",
                          request_sha256=self.pin)

    def reconcile(self, **fields):
        return reconcile_fault(self.store, "example", self.settings, expected_revision=4,
                               expected_request_sha256=self.pin, **fields)

    def record(self, **changes):
        raw = encode_json({**self.pause, **changes}).encode("ascii")
        return self.reconcile(record_pause=raw, expected_response_sha256=hashlib.sha256(raw).hexdigest())

    def test_original_pause_stays_paused_without_dispatch_or_spending(self):
        with self.assertRaises(ValidationError):
            self.reconcile()
        self.record()
        self.command.assert_not_called()
        self.store.loop_update.assert_called_once()
        args, kwargs = self.store.loop_update.call_args
        self.assertEqual(args[:2], ("example", 4))
        saved = args[2]
        self.assertEqual((saved["state"], saved["pause_origin"], saved["step"]), ("paused", "recorded", 4))
        self.assertIsNone(saved["request"])
        self.assertNotIn("fault_code", saved)
        for key in ("budget", "spent", "grants", "jobs", "pending", "claim"):
            self.assertEqual(saved[key], self.row[key])
        self.assertEqual(kwargs["decision"], (3, saved["decision"]))
        self.assertEqual(saved["decision"]["request_sha256"], self.pin)
        self.assertEqual(saved["decision"]["recorded_response_sha256"], digest(encode_json(self.pause)))
        self.assertEqual(kwargs.get("stage", []), [])
        self.assertFalse(kwargs.get("admit"))
        self.store.loop_get.return_value = {**saved, "revision": 5}
        with self.assertRaises(ValidationError):
            set_pause(self.store, "example", self.settings, None, expected_revision=5,
                      expected_request_sha256=self.pin)
        self.store.loop_update.assert_called_once()

    def test_cli_pins_the_original_bytes_and_marks_the_pause(self):
        raw = encode_json(self.pause).encode("ascii") + b"\n"
        pin = hashlib.sha256(raw).hexdigest()
        with (patch("fse.cli.Project.load"), patch("fse.cli.open_store"),
              patch("fse.cli.execution_store", return_value=self.store),
              patch("fse.cli.WorkerSettings.load", return_value=self.settings),
              patch("fse.cli._spec_bytes", return_value=raw) as read, patch("sys.stdout", new=io.StringIO())):
            self.assertEqual(main(["loop", "reconcile", "--task", "example", "--expected-revision", "4",
                                   "--expected-request-sha256", self.pin, "--record-pause", "reply.json",
                                   "--expected-response-sha256", pin]), 0)
        read.assert_called_once_with("reply.json")
        saved = self.store.loop_update.call_args.args[2]
        self.store.loop_get.return_value = {**saved, "revision": 5, "anchor_sha256": "a" * 64,
                                            "candidate": {}, "hypothesis": None}
        self.store.job.return_value = {"state": "failed"}
        status = loop_status(self.store, "example")
        self.assertEqual(status["decision"]["recorded_response_sha256"], pin)
        self.assertEqual(status["pause_kind"], "recorded_pause")
        self.assertEqual(status["resume_condition"], "verify_authorization")
        self.assertIsNone(status["next_action"])

    def test_rejects_substitutions_and_any_other_action(self):
        for change in (dict(action="next"), dict(action="controls"), dict(action="complete"),
                       dict(action="defer", verdict="awaiting_response"), dict(jobs=[]),
                       dict(request_sha256="c"*64), dict(schema_version=True)):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.record(**change)
        raw = encode_json(self.pause).encode("ascii")
        pin = hashlib.sha256(raw).hexdigest()
        for fields in [dict(record_pause=raw), dict(expected_response_sha256=pin),
                       dict(record_pause=raw + b" ", expected_response_sha256=pin)]:
            with self.assertRaises(ValidationError):
                self.reconcile(**fields)
        self.store.loop_update.assert_not_called()

    def test_only_exact_expiry_groups_and_identical_evidence(self):
        for amount in (0, 1, 3, 4, 6, 9, True):
            self.bind(amount)
            with self.subTest(amount=amount), self.assertRaises(ValidationError):
                self.record()
        self.bind(8)
        for changed in (self.snapshot(0, "completed"), None):
            self._request.return_value = changed
            with self.assertRaises(ValidationError):
                self.record()
        self._request.return_value = self.snapshot(0)
        self.store.loop_update.assert_not_called()
        self.record()
        self.store.loop_update.assert_called_once()

    def test_expiry_does_not_excuse_other_drift(self):
        for change in (dict(jobs=3), dict(new_candidates=0), dict(jobs=True)):
            self.bind(5)
            self.row["request"]["budget_remaining"].update(change)
            with self.assertRaises(ValidationError):
                self.record()
        self.bind(5)
        self.row["request"]["evidence"][0]["state"] = "completed"
        with self.assertRaises(ValidationError):
            self.record()
        self.bind(5)
        self.row["grants"][0]["grant_sha256"] = "0" * 64
        with self.assertRaises(ValidationError):
            self.record()
        self.store.loop_update.assert_not_called()

    def recorded(self):
        self.record()
        saved = self.store.loop_update.call_args.args[2]
        self.store.loop_update.reset_mock()
        self.store.loop_get.return_value = {**saved, "revision": 5}
        self.store.loop_history.return_value = [{"step": 3, "decision": saved["decision"]}]
        return dict(expected_revision=5, expected_request_sha256=self.pin,
                    expected_recorded_response_sha256=saved["decision"]["recorded_response_sha256"])

    def test_recorded_pause_is_distinct_from_planner_and_operator_recovery(self):
        pins = self.recorded()
        row = self.store.loop_get.return_value
        with patch("fse.loop._evidence_identity") as verify:
            for fields in ({}, {"expected_recorded_response_sha256": pins["expected_recorded_response_sha256"]},
                           {**pins, "expected_revision": 4}, {**pins, "expected_request_sha256": "0" * 64},
                           {**pins, "expected_recorded_response_sha256": "0" * 64},
                           {**pins, "expected_recorded_response_sha256": None}):
                with self.subTest(fields=fields), self.assertRaises(ValidationError):
                    set_pause(self.store, "example", self.settings, None, **fields)
            for change in (dict(pause_origin="planner"), dict(pause_origin="operator"), dict(request={}),
                           dict(pending={}), dict(claim={}), dict(awaiting_request_sha256=self.pin),
                           dict(pause_reason="different"), dict(recipe_sha256="changed")):
                self.store.loop_get.return_value = {**row, **change}
                with self.subTest(change=change), self.assertRaises(ValidationError):
                    set_pause(self.store, "example", self.settings, None, **pins)
            verify.assert_not_called()
            self.store.loop_update.assert_not_called()
            self.store.loop_get.return_value = row
            history = self.store.loop_history.return_value
            for stale in ([], [{"step": 4, "decision": row["decision"]}], [{"step": 3, "decision": {}}]):
                self.store.loop_history.return_value = stale
                with self.assertRaises(ValidationError):
                    set_pause(self.store, "example", self.settings, None, **pins)
            self.store.loop_history.return_value = history
            self.store.loop_update.assert_not_called()
            self.store.loop_update.return_value = None
            with self.assertRaises(ValidationError):
                set_pause(self.store, "example", self.settings, None, **pins)
            verify.assert_called_once()
            self.store.loop_update.assert_called_once()

    def test_separate_guarded_cli_resume_preserves_receipt_and_expiry(self):
        pins = self.recorded()
        row = self.store.loop_get.return_value
        with (patch("fse.cli.Project.load"), patch("fse.cli.open_store"),
              patch("fse.cli.execution_store", return_value=self.store),
              patch("fse.cli.WorkerSettings.load", return_value=self.settings),
              patch("fse.loop._evidence_identity") as verify, patch("sys.stdout", new=io.StringIO())):
            self.assertEqual(main(["loop", "resume", "--task", "example", "--expected-revision", "5",
                                   "--expected-request-sha256", self.pin, "--expected-recorded-response-sha256",
                                   pins["expected_recorded_response_sha256"]]), 0)
        verify.assert_called_once_with(self.store, row)
        self.store.loop_update.assert_called_once_with("example", 5, {
            **row, "state": "active", "pause_origin": None, "pause_reason": None, "fault_code": None})
        self.command.assert_not_called()

    def test_user_pause_and_stale_revision_always_win(self):
        for change in (dict(pause_origin="operator"), dict(revision=5), dict(claim={"id": "other"}),
                       dict(pending={}), dict(fault_code="verification_failed"), dict(state="active",
                       pause_origin=None, awaiting_request_sha256=self.pin)):
            self.store.loop_get.return_value = dict(self.row, **change)
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.record()
        self.store.loop_update.assert_not_called()
        self.store.loop_get.return_value = self.row
        self.store.loop_update.return_value = None
        with self.assertRaises(ValidationError):
            self.record()
        self.store.loop_update.assert_called_once()
