"""Regression coverage for additive, expiring loop Hyperopt grants."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fse.project import Project
from fse.store import Store
from fse.loop import _admit, _remaining, loop_status
from fse.spec import ValidationError
from fse.grants import allocate_granted


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "loop" / "synthetic-project"


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class LoopGrantTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="fse-loop-grant-")
        self.addCleanup(temp.cleanup)
        self.project_root = Path(temp.name) / "project"
        shutil.copytree(FIXTURE, self.project_root)
        project = Project.create(self.project_root, None, None)
        self.store = Store(project)
        self.store.initialize()
        self.project_id = str(project.id)
        self.task = "grant-study"
        self.anchor = sha(b"original task anchor")
        self.start_sha = sha(b"original start input")
        self.store.loop_register({
            "task": self.task, "profile": "grant-test", "state": "active",
            "anchor_sha256": self.anchor, "start_sha256": self.start_sha,
            "recipe_sha256": sha(b"recipe"), "require_analysis": False,
            "contract": {"loop": {"max_iterations": 10}},
            "candidate": {"version": "base", "entrypoint": "Strategy", "parameters": {}},
            "hypothesis": "original", "next_iteration": 1, "jobs": [], "versions": ["base"],
            "prior_jobs": [], "source": {"jobs": []}, "step": 0,
            "pending": None, "decision": None, "claim": None, "request": None,
            "pause_reason": None,
            "budget": {"jobs": 1, "hyperopt_epochs": 5, "new_candidates": 0},
            "spent": {"jobs": 0, "hyperopt_epochs": 0, "new_candidates": 0},
            "grants": [],
        })
        self.evidence_ref = None
        self.expiry = int(time.time()) + 3600

    def grant(self, *, key="approval-1", epochs=7, expires=None, reuse_evidence=False,
              evidence_changes=None, resume=False, **changes):
        authorization = {
            "schema_version": 1, "task": self.task, "project_id": self.project_id,
            "anchor_sha256": self.anchor, "idempotency_key": key,
            "hyperopt_epochs": epochs, "expires_at": self.expiry if expires is None else expires,
        }
        authorization.update(changes)
        explicit_evidence = changes.get("evidence")
        evidence_path = self.project_root / "authorization.json"
        if reuse_evidence and self.evidence_ref is not None:
            authorization["evidence"] = self.evidence_ref
        else:
            evidence = {key: authorization[key] for key in (
                "schema_version", "task", "project_id", "anchor_sha256", "idempotency_key",
                "hyperopt_epochs", "expires_at",
            )}
            evidence.update(evidence_changes or {})
            evidence_raw = json.dumps(evidence, sort_keys=True).encode()
            evidence_path.write_bytes(evidence_raw)
            self.evidence_ref = {"path": "authorization.json", "sha256": sha(evidence_raw)}
            authorization["evidence"] = self.evidence_ref
        if explicit_evidence is not None:
            authorization["evidence"] = explicit_evidence
        path = self.project_root / f"grant-{threading.get_ident()}.json"
        path.write_text(json.dumps(authorization), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-m", "fse.cli", "--project", str(self.project_root),
             "loop", "grant-hyperopt", "--task", self.task, "--file", str(path),
             *(["--resume"] if resume else [])],
            cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONDONTWRITEBYTECODE": "1"},
            capture_output=True, text=True, check=False,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        return {"error": result.stderr, "returncode": result.returncode}

    def test_existing_loop_has_no_grant_ledger_until_its_first_grant(self):
        saved = self.store.loop_get(self.task)
        del saved["grants"]
        self.store.loop_update(self.task, saved["revision"], saved)
        status = loop_status(self.store, self.task)
        self.assertEqual(status["grants"], [])
        self.assertEqual(status["authorized_budget_remaining"], status["budget_remaining"])
        self.assertNotIn("grants", self.store.loop_get(self.task))
        self.assertFalse(self.grant()["replayed"])
        self.assertEqual(loop_status(self.store, self.task)["granted_budget_remaining"], 7)

    def test_grant_is_additive_audited_and_idempotent(self):
        before = self.store.loop_get(self.task)
        expires = int(time.time()) + 3600
        first = self.grant(expires=expires)
        second = self.grant(expires=expires)
        after = self.store.loop_get(self.task)
        self.assertIn("revision", first, first)
        self.assertEqual(first["revision"], before["revision"] + 1)
        self.assertEqual(second["revision"], first["revision"])
        for key in ("anchor_sha256", "start_sha256", "budget", "spent", "jobs"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(len(after["grants"]), 1)
        self.assertEqual(after["grants"][0]["hyperopt_epochs"], 7)
        self.assertEqual(after["grants"][0]["evidence"], self.evidence_ref)
        status = loop_status(self.store, self.task)
        self.assertEqual(status["budget_remaining"]["hyperopt_epochs"], 5)
        self.assertEqual(status["authorized_budget_remaining"]["hyperopt_epochs"], 12)
        self.assertEqual(status["granted_budget_remaining"], 7)

    def test_rejects_binding_conflict_bad_evidence_and_expired_authority(self):
        self.assertNotEqual(self.grant(project_id="00000000-0000-0000-0000-000000000000")["returncode"], 0)
        self.assertNotEqual(self.grant(anchor_sha256=sha(b"other"))["returncode"], 0)
        self.assertNotEqual(self.grant(hyperopt_epochs=0)["returncode"], 0)
        self.assertNotEqual(self.grant(expires=int(time.time()) - 1)["returncode"], 0)
        self.assertNotEqual(self.grant(evidence={"path": "authorization.txt", "sha256": sha(b"tampered")})["returncode"], 0)
        self.assertNotEqual(self.grant(evidence_changes={"schema_version": True})["returncode"], 0)
        self.assertEqual(self.store.loop_get(self.task)["grants"], [])

    def test_idempotency_key_cannot_be_reused_for_different_authority(self):
        self.grant()
        conflict = self.grant(epochs=8)
        self.assertNotEqual(conflict["returncode"], 0)
        self.assertEqual(len(self.store.loop_get(self.task)["grants"]), 1)

    def test_evidence_must_bind_the_authorization_and_cannot_be_replayed_under_another_key(self):
        self.grant()
        replay = self.grant(key="approval-2", reuse_evidence=True)
        self.assertNotEqual(replay["returncode"], 0)
        self.assertEqual(len(self.store.loop_get(self.task)["grants"]), 1)

    def test_active_claim_is_not_invalidated(self):
        record = self.store.loop_get(self.task)
        changed = {**record, "claim": {"id": "claim-1", "expires": int(time.time()) + 300}}
        self.store.loop_update(self.task, record["revision"], changed)
        result = self.grant()
        self.assertNotEqual(result["returncode"], 0)
        self.assertEqual(self.store.loop_get(self.task)["claim"]["id"], "claim-1")

    def test_persisted_request_is_not_invalidated_even_after_pause(self):
        record = self.store.loop_get(self.task)
        updated = {**record, "state": "paused", "request": {"request_sha256": sha(b"callback")},
                   "claim": None}
        self.store.loop_update(self.task, record["revision"], updated)
        result = self.grant()
        self.assertNotEqual(result["returncode"], 0)
        latest = self.store.loop_get(self.task)
        self.assertEqual(latest["request"], updated["request"])
        self.assertEqual(latest["grants"], [])

    def test_expired_epochs_are_not_available(self):
        expires = int(time.time()) + 3600
        self.grant(expires=expires)
        record = self.store.loop_get(self.task)
        self.assertEqual(_remaining(record, now=expires - 1)["hyperopt_epochs"], 12)
        self.assertEqual(_remaining(record, now=expires)["hyperopt_epochs"], 5)

    def test_debit_is_separate_and_expired_approval_is_skipped(self):
        record = self.store.loop_get(self.task)
        record["grants"] = [
            {"expires_at": 9, "hyperopt_epochs": 8},
            {"expires_at": 11, "hyperopt_epochs": 4, "spent": 1},
            {"expires_at": 12, "hyperopt_epochs": 9},
        ]
        updated = allocate_granted(record, 8, now=10)
        self.assertEqual([g.get("spent", 0) for g in updated], [0, 4, 5])
        self.assertEqual(record["grants"][1]["spent"], 1)
        self.assertEqual(_remaining({**record, "grants": updated}, now=10)["hyperopt_epochs"], 9)
        with self.assertRaises(ValidationError):
            allocate_granted(record, 13, now=10)

    def test_expired_pending_work_is_not_admitted_or_consumed(self):
        record = self.store.loop_get(self.task)
        record.update(
            spent={"jobs": 0, "hyperopt_epochs": 5, "new_candidates": 0},
            grants=[{"idempotency_key": "expired", "hyperopt_epochs": 7,
                     "expires_at": int(time.time()) - 1, "spent": 0}],
            pending={"jobs": [{"job_id": "not-submitted", "iteration": 1}],
                     "cost": {"jobs": 1, "hyperopt_epochs": 8, "new_candidates": 0},
                     "candidate": record["candidate"], "hypothesis": record["hypothesis"]},
        )
        with self.assertRaises(ValidationError):
            _admit(self.store, record)
        latest = self.store.loop_get(self.task)
        self.assertIsNone(latest["pending"])
        self.assertEqual(latest["spent"]["hyperopt_epochs"], 0)

    def test_concurrent_replay_records_one_grant_and_one_revision(self):
        expires = int(time.time()) + 3600
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.grant(key="parallel-approval", expires=expires), range(2)))
        self.assertTrue(all("revision" in result for result in results), results)
        record = self.store.loop_get(self.task)
        self.assertEqual(len(record["grants"]), 1)
        self.assertEqual(record["revision"], 2)

    def test_grant_resumes_exhausted_loop_only_when_hyperopt_is_the_blocker(self):
        record = self.store.loop_get(self.task)
        exhausted = {**record, "state": "budget_exhausted",
                     "decision": {"requested_budget": {"jobs": 1, "hyperopt_epochs": 7,
                                                          "new_candidates": 0}}}
        self.store.loop_update(self.task, record["revision"], exhausted)
        missing_flag = self.grant()
        self.assertNotEqual(missing_flag["returncode"], 0)
        unchanged = self.store.loop_get(self.task)
        self.assertEqual(unchanged["state"], "budget_exhausted")
        result = self.grant(resume=True)
        self.assertEqual(result["grant"]["resume_budget_exhausted"], True)
        resumed = self.store.loop_get(self.task)
        self.assertEqual(resumed["state"], "active")
        self.assertEqual(resumed["step"], 1)
        self.assertIn(self.task, [row["task"] for row in self.store.loop_active("grant-test")])
        self.assertEqual(resumed["decision"]["requested_budget"]["hyperopt_epochs"], 7)
        replay = self.grant(resume=True)
        self.assertTrue(replay["replayed"])
        self.assertEqual(self.store.loop_get(self.task)["step"], 1)


if __name__ == "__main__":
    unittest.main()
