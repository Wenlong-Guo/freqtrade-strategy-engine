"""Host callback handoffs using only synthetic envelopes and a memory store."""
import unittest
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from fse import loop
from fse.spec import ValidationError, encode_json
from fse.worker import WorkerSettings


class CallbackHandoffTest(unittest.TestCase):
    def setUp(self):
        self.store = Mock(spec=["project_id", "project", "loop_get", "loop_update"])
        self.store.project_id = "unit"
        self.store.project = SimpleNamespace(root=None)
        self.settings = WorkerSettings(profile="unit", continuation={"argv": ["unused"]},
                                       analysis=None, executable=None)
        self.store.loop_get.side_effect = lambda task: deepcopy(self.row)
        self.store.loop_update.side_effect = self.write
        self.inside = False
        self.external: dict[str, Any] = {"evidence": [{"id": "item"}], "verdict": None}
        self.enterContext(patch.object(loop, "verify_external", return_value=self.external))
        self.enterContext(patch.object(loop, "_command", side_effect=AssertionError("No dispatch")))
        self.row: dict[str, Any] = dict(
            task="task", profile="unit", step=2, revision=7, state="active", source={"id": "unit"},
            recipe_sha256=loop._recipe(self.settings), anchor_sha256="b" * 64, pause_reason=None,
            candidate={}, decision=None, pending=None, claim=None, contract={}, hypothesis="",
            jobs=[], prior_jobs=[], spent=dict.fromkeys(loop.BUDGET, 0), budget=dict.fromkeys(loop.BUDGET, 0))
        self.original = deepcopy(loop._request(self.store, self.row, self.settings, verify_only=True))
        assert self.original is not None
        self.pin = self.original["request_sha256"]
        self.row.update(request=deepcopy(self.original), awaiting_request_sha256=self.pin)
        self.change = {}

    def write(self, task, revision, record):
        self.assertEqual((task, revision), ("task", self.row["revision"]))
        self.row = dict(deepcopy(record), revision=revision + 1)
        return deepcopy(self.row)

    @contextmanager
    def guard(self, stage, revision, raw):
        self.assertEqual(raw, encode_json(self.original).encode("ascii"))
        receipt = dict(stage=stage, project_id="unit", task="task", step=2, revision=revision, request_sha256=self.pin,
                       status="verified_no_send", proof_sha256="d" * 64, authorization_sha256="a" * 64)
        if stage == "activate":
            receipt["event_sha256"] = "e" * 64
        self.inside = True
        try:
            yield {**receipt, **self.change}
        finally:
            self.inside = False

    def handoff(self, stage, **kwargs):
        args = dict(expected_revision=self.row["revision"], expected_request_sha256=self.pin, guard=self.guard)
        return loop.handoff_undelivered(self.store, "task", self.settings, stage=stage, **{**args, **kwargs})

    def test_seal_restart_and_distinct_successor(self):
        before = deepcopy(self.row)
        def guarded_write(*args):
            self.assertTrue(self.inside)
            return self.write(*args)
        self.store.loop_update.side_effect = guarded_write
        held = self.handoff("seal")
        self.assertEqual(held["state"], "awaiting_event")
        self.assertEqual(held["retired_request_sha256"], self.pin)
        self.assertIsNone(self.row["request"])
        self.assertIsNone(self.row.get("awaiting_request_sha256"))
        self.assertEqual(self.row["retired_callback"]["request"], self.original)
        self.row = loop.parse_json(encode_json(self.row))
        with self.assertRaises(ValidationError):
            self.handoff("seal", expected_revision=7)
        self.handoff("activate")
        successor = self.row["request"]
        self.assertEqual(self.row["state"], "active")
        self.assertNotEqual(successor["request_sha256"], self.pin)
        self.assertEqual(successor["callback_origin"]["request_sha256"], self.pin)
        self.assertEqual(self.row["callback_handoffs"][0]["request"], self.original)
        for key in ("task", "step", "spent", "budget", "decision", "pending", "jobs", "claim", "recipe_sha256"):
            self.assertEqual(before[key], self.row[key])
        loop._verify_saved_request(self.store, self.row, self.settings)
        with self.assertRaises(ValidationError):
            self.handoff("activate")
        with self.assertRaises(ValidationError):
            loop._decision(encode_json(dict(schema_version=1, request_sha256=self.pin, action="defer",
                                            verdict="awaiting_response", reason="old")).encode(), successor)
        later = loop._request(self.store, dict(self.row, step=3), self.settings, verify_only=True)
        assert later is not None
        self.assertNotIn("callback_origin", later)
        self.assertEqual(self.store.loop_update.call_count, 2)

    def test_no_conflicted_or_busy_retirement(self):
        initial = self.row
        for change in ({"state": "paused"}, {"claim": {}}, {"pending": {}}, {"pause_origin": "operator"},
                       {"fault_code": "command_failed"}, {"awaiting_request_sha256": None},
                       {"awaiting_request_sha256": "f" * 64}, {"recipe_sha256": "a" * 64}):
            self.row = {**initial, **change}
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.handoff("seal")
        self.row = initial
        for change in ({"status": "unknown"}, {"status": "attempted"}, {"status": "answered"},
                       {"stage": "activate"}, {"conflict": True}, {"proof_sha256": self.pin},
                       {"proof_sha256": "a" * 64}, {"status": "consumed"}, {"revision": True},
                       {"proof_sha256": None}, {"authorization_sha256": "bad"}, {"revision": 8},
                       {"task": "other"}, {"project_id": "other"}, {"request_sha256": "a" * 64}, {"step": 3}):
            self.change = change
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.handoff("seal")
        self.store.loop_update.assert_not_called()

    def test_interrupted_handoff_and_competing_writer(self):
        with self.assertRaises(TimeoutError):
            self.handoff("seal", guard=Mock(side_effect=TimeoutError))
        self.store.loop_update.assert_not_called()
        self.handoff("seal")
        self.store.loop_update.side_effect = None
        self.store.loop_update.return_value = None
        with self.assertRaises(ValidationError):
            self.handoff("activate")
        self.assertEqual(self.store.loop_update.call_count, 2)
        self.assertEqual(self.row["state"], "awaiting_event")

    def test_suppressed_error_cannot_report_success(self):
        @contextmanager
        def suppress(*args):
            try:
                yield {}
            except ValidationError:
                pass
        with self.assertRaises(ValidationError):
            self.handoff("seal", guard=suppress)
        self.store.loop_update.assert_not_called()

    def test_lost_commit_receipt(self):
        def lost(*args):
            self.write(*args)
            raise TimeoutError
        self.store.loop_update.side_effect = lost
        for stage, state in (("seal", "awaiting_event"), ("activate", "active")):
            previous = self.row["revision"]
            with self.assertRaises(TimeoutError):
                self.handoff(stage)
            with self.assertRaises(ValidationError):
                self.handoff(stage, expected_revision=previous)
            self.assertEqual(self.row["state"], state)
        self.assertEqual(self.store.loop_update.call_count, 2)

    def test_digest_requires_exact_types_and_successor_reads_evidence_once(self):
        self.row["request"]["step"] = 2.0
        with self.assertRaises(ValidationError):
            self.handoff("seal", guard=Mock(side_effect=AssertionError("Bad digest reached the transport")))
        self.row["request"] = deepcopy(self.original)
        self.handoff("seal")
        with patch.object(loop, "verify_external", side_effect=[self.external]) as verify:
            self.handoff("activate")
            verify.assert_called_once()
        old_reader = dict(self.row, callback_handoffs=[])
        with self.assertRaises(ValidationError):
            loop._verify_saved_request(self.store, old_reader, self.settings)

    def test_another_handoff_cannot_reuse_a_proof_or_event(self):
        self.handoff("seal")
        self.handoff("activate")
        self.original = deepcopy(self.row["request"])
        self.pin = self.original["request_sha256"]
        self.row.update(awaiting_request_sha256=self.pin)
        with self.assertRaises(ValidationError):
            self.handoff("seal")
        self.change = {"proof_sha256": "f" * 64}
        self.handoff("seal")
        with self.assertRaises(ValidationError):
            self.handoff("activate")
        self.change["event_sha256"] = "c" * 64
        self.handoff("activate")
        self.assertEqual(len(self.row["callback_handoffs"]), 2)
        loop._verify_saved_request(self.store, self.row, self.settings)

    def test_operator_pause_survives_and_resume_only_restores_wait(self):
        self.handoff("seal")
        with self.assertRaises(ValidationError):
            loop.set_pause(self.store, "task", self.settings, None)
        loop.set_pause(self.store, "task", None, "operator")
        with self.assertRaises(ValidationError):
            self.handoff("activate")
        loop.set_pause(self.store, "task", self.settings, None)
        self.assertEqual(self.row["state"], "awaiting_event")
        self.assertIsNone(self.row["request"])

    def test_legacy_resume_cannot_reopen_the_retired_request(self):
        self.handoff("seal")
        loop.set_pause(self.store, "task", None, "operator")
        self.row.update(state="active", pause_origin=None, pause_reason=None)
        self.assertEqual(self.row["awaiting_request_sha256"], self.pin)
        self.assertEqual(self.row["request"], {"sealed_request_sha256": self.pin})
        with self.assertRaises(ValidationError):
            loop.reconcile_fault(self.store, "task", self.settings, expected_revision=self.row["revision"],
                                 expected_request_sha256=self.pin)
        with self.assertRaises(ValidationError):
            loop._verify_saved_request(self.store, self.row, self.settings)
        self.assertEqual(self.store.loop_update.call_count, 2)

    def test_activation_rechecks_authority_evidence_and_new_event(self):
        self.handoff("seal")
        for change in ({"proof_sha256": "f" * 64}, {"authorization_sha256": "b" * 64},
                       {"event_sha256": None}, {"event_sha256": self.pin}, {"event_sha256": "d" * 64},
                       {"status": "unknown"}):
            self.change = change
            with self.subTest(change=change), self.assertRaises(ValidationError):
                self.handoff("activate")
        self.change = {}
        self.external["evidence"][0]["id"] = "changed"
        with self.assertRaises(ValidationError):
            self.handoff("activate")
        self.assertEqual(self.store.loop_update.call_count, 1)
