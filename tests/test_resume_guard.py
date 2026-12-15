"""Race a host checkpoint against a user pause without running the host."""
import unittest
from unittest.mock import Mock, patch

from fse.loop import set_pause
from fse.spec import ValidationError


class ResumeGuardTest(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.row = dict(task="example", revision=9, state="paused", pause_origin="planner",
                        decision={"action": "pause", "request_sha256": "a"*64}, pause_reason="pending",
                        profile="research", recipe_sha256="recipe")
        self.store.loop_get.return_value = self.row
        self.settings = Mock(profile="research")
        self.settings.profile = "research"
        for name, value in (("_recipe", "recipe"), ("_evidence_identity", None), ("loop_status", {})):
            stub = patch("fse.loop."+name, return_value=value)
            stub.start()
            self.addCleanup(stub.stop)

    def resume(self, revision=9, key="a"*64):
        return set_pause(self.store, "example", self.settings, None,
                         expected_revision=revision, expected_request_sha256=key)

    def test_requires_both_exact_bindings(self):
        for rev, pin in ((8,"a"*64), (None,"a"*64), (9,None), (9,"b"*64), (True,"a"*64)):
            with self.assertRaises(ValidationError):
                self.resume(rev,pin)
        self.store.loop_update.assert_not_called()
        self.resume()
        self.assertEqual(self.store.loop_update.call_args.args[2]["state"], "active")

    def test_user_pause_overrides_wait_and_blocks_recovery(self):
        set_pause(self.store, "example", None, "pending")
        updates = self.store.loop_update.call_args.args[2]
        self.assertEqual(updates["pause_origin"], "operator")
        self.store.loop_get.return_value = updates
        with self.assertRaises(ValidationError):
            self.resume()

    def reconcile(self):
        from fse.loop import reconcile_fault
        return reconcile_fault(self.store, "example", self.settings,
                               expected_revision=9, expected_request_sha256="b"*64)

    def fault(self):
        self.row.update(pause_origin="fault", pending=None, claim=None, source=None,
                        pause_reason="Project continuation failed (command_failed).",
                        request={"request_sha256": "b"*64, "evidence": [{"state": "completed"}]},
                        jobs=[{"job_id": "test"}])

    def test_reconcile_preserves_request_and_never_retries_a_race(self):
        self.fault()
        with patch("fse.loop._request", return_value=self.row["request"]) as recheck:
            self.reconcile()
            recheck.assert_called_once_with(self.store, self.row, self.settings, verify_only=True)
            updated = self.store.loop_update.call_args.args[2]
            self.assertEqual(updated, dict(self.row, state="active", pause_reason=None, pause_origin=None))
            self.store.loop_update.reset_mock()
            self.store.loop_update.return_value = None
            with self.assertRaises(ValidationError):
                self.reconcile()
            self.store.loop_update.assert_called_once()

    def test_legacy_timeout_requires_reconciliation_and_rejects_an_operator_race(self):
        self.fault()
        self.row["pause_reason"] = "Project continuation failed (timed_out)."
        with self.assertRaises(ValidationError):
            set_pause(self.store, "example", self.settings, None)
        self.store.loop_update.assert_not_called()
        with patch("fse.loop._request", return_value=self.row["request"]):
            self.store.loop_update.return_value = None
            with self.assertRaises(ValidationError):
                self.reconcile()
        self.store.loop_update.assert_called_once()

    def test_failed_receipt_can_wait_for_its_reply_without_changing_the_outcome(self):
        from fse.loop import _save_decision

        self.fault()
        request = self.row["request"]
        request["evidence"] = [{"job_id": "test", "state": "failed", "result_sha256": "c" * 64}]
        active = dict(self.row, state="active", pause_origin=None, pause_reason=None,
                      claim={"id": "one"}, step=3, spent={"jobs": 1})
        _save_decision(self.store, active, request, {"action": "defer"})
        waiting = dict(active, claim=None, awaiting_request_sha256=request["request_sha256"])
        self.store.loop_update.assert_called_once_with("example", 9, waiting)
        self.store.loop_update.reset_mock()
        self.store.loop_get.return_value = waiting
        with patch("fse.loop._request", return_value=request) as verify:
            self.reconcile()
            verify.assert_called_once_with(self.store, waiting, self.settings, verify_only=True)
        self.store.loop_update.assert_called_once_with("example", 9, dict(active, claim=None))
        self.assertEqual(request["evidence"][0]["state"], "failed")

    def test_callback_fault_with_a_failed_receipt_still_requires_exact_evidence(self):
        self.fault()
        self.row["jobs"].append({"job_id": "other"})
        request = self.row["request"]
        request["evidence"].append({"job_id": "other", "state": "failed", "result_sha256": "c" * 64})
        altered = dict(request, evidence=[*request["evidence"][:1], dict(request["evidence"][1], state="completed")])
        with patch("fse.loop._request", return_value=altered), self.assertRaises(ValidationError):
            self.reconcile()
        self.store.loop_update.assert_not_called()
        with patch("fse.loop._request", return_value=request):
            self.reconcile()
        self.store.loop_update.assert_called_once_with(
            "example", 9, dict(self.row, state="active", pause_origin=None, pause_reason=None))

    def test_unfinished_or_missing_receipts_cannot_wait_or_reconcile(self):
        from fse.loop import _save_decision

        self.fault()
        request = self.row["request"]
        for evidence in ([], [{}], [{"state": "claimed"}], [{"state": "queued"}],
                         [{"state": "failed"}, {"state": "completed"}]):
            with self.subTest(evidence=evidence):
                request["evidence"] = evidence
                with self.assertRaises(ValidationError):
                    _save_decision(self.store, self.row, request, {"action": "defer"})
                with patch("fse.loop._request", return_value=request), self.assertRaises(ValidationError):
                    self.reconcile()
        self.store.loop_update.assert_not_called()

    def test_external_receipts_still_use_the_original_source(self):
        self.fault()
        self.row.update(jobs=[], source={"ref": "archive"})
        self.row["request"]["evidence"] = [{"receipt": "external"}]
        with patch("fse.loop._request", return_value=self.row["request"]) as verify:
            self.reconcile()
            verify.assert_called_once_with(self.store, self.row, self.settings, verify_only=True)
        self.store.loop_update.assert_called_once()

    def test_reconcile_fails_closed_on_other_faults_or_changed_evidence(self):
        self.fault()
        for key, value in (("revision", 10), ("pause_origin", "operator"), ("pause_origin", "planner"),
                           ("pause_reason", "bad archive"), ("request", None), ("jobs", []),
                           ("profile", "other"), ("recipe_sha256", "other"), ("state", "active"),
                           ("claim", {"id": "one"}), ("pending", {})):
            with self.subTest(key=key), self.assertRaises(ValidationError):
                self.store.loop_get.return_value = dict(self.row, **{key: value})
                self.reconcile()
        self.store.loop_get.return_value = self.row
        with patch("fse.loop._request", return_value={"request_sha256": "b"*64}), self.assertRaises(ValidationError):
            self.reconcile()
        self.store.loop_update.assert_not_called()

    def test_recovery_does_not_retry_an_intervening_write(self):
        self.store.loop_update.return_value = None
        with self.assertRaises(ValidationError):
            self.resume()
        self.store.loop_update.assert_called_once()
