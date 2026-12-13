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

    def test_recovery_does_not_retry_an_intervening_write(self):
        self.store.loop_update.return_value = None
        with self.assertRaises(ValidationError):
            self.resume()
        self.store.loop_update.assert_called_once()
