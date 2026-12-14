from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor

from fse.discovery import status, publish, clean
from fse.spec import ValidationError


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.task = "experiment"
        self.event = {"id": "e1", "at": "2025-01-01T00:00:00Z", "kind": "research.discovery_requested"}
        self.value = {"state": "discovering", "events": [self.event], "updated_at": self.event["at"]}

    def publish(self, **change):
        return publish(self.root, self.task, {**self.value, **change})

    def test_empty_legacy_concurrent_and_replayed(self):
        self.assertEqual(status(self.root, self.task), {})
        self.assertFalse((self.root / ".fse").exists())
        with ThreadPoolExecutor(max_workers=3) as pool:
            snapshots = list(pool.map(lambda _: self.publish(), range(4)))
        self.assertTrue(all(s == snapshots[0] for s in snapshots))
        self.assertEqual(len(status(self.root, self.task)["events"]), 1)
        with self.assertRaises(ValidationError):
            self.publish(events=[{**self.event, "detail": "conflict"}])
        with self.assertRaises(ValidationError):
            self.publish(updated_at="2024-12-31T00:00:00Z")

    def test_interrupted_replace_and_restore(self):
        saved = self.publish()
        with patch("fse.discovery.os.replace", side_effect=OSError):
            with self.assertRaises(OSError):
                self.publish(state="ready", updated_at="2025-01-02T00:00:00Z")
        self.assertEqual(status(self.root, self.task), saved)
        self.assertEqual(self.publish(state="ready", events=[], updated_at="2025-01-02T00:00:00Z")["events"], saved["events"])

    def test_safety_and_filtering(self):
        obj = clean(dict(reason="bearer AAA", raw="private", counts={"ready": True, "ideas": 3},
                         sources=[dict(title="Reference", url="https://example.org/research?x=secret"),
                                  dict(title="Local", url="https://127.0.0.1/a")]), self.task)
        self.assertNotIn("reason", obj)
        self.assertNotIn("raw", obj)
        self.assertEqual(obj["counts"], {"ideas": 3})
        self.assertEqual([row["url"] for row in obj["sources"]], ["https://example.org/research"])
        for name in ("../file", "..", "NUL", "a/b", "a\\b"):
            with self.assertRaises(ValidationError):
                status(self.root, name)
        with self.assertRaises(ValidationError):
            clean({"task": "other"}, self.task)
