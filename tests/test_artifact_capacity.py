"""Capacity and identity tests use sparse temporary files, never project artifacts."""

import hashlib
import tempfile
import unittest
from pathlib import Path

from fse.archive import MAX_ARTIFACT_BYTES, MAX_BUNDLE_BYTES
from fse.native import _read_artifact
from fse.spec import ValidationError


class ArtifactCapacityTest(unittest.TestCase):
    def test_large_native_log_and_result(self):
        self.assertEqual((MAX_ARTIFACT_BYTES, MAX_BUNDLE_BYTES), (256 << 20, 512 << 20))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "output"
            for mib in (32, 64, 180):
                with self.subTest(mib=mib):
                    size = mib << 20
                    with path.open("wb") as stream:
                        stream.truncate(size)
                    with path.open("rb") as stream:
                        pin = hashlib.file_digest(stream, "sha256").hexdigest()
                    self.assertEqual(
                        len(_read_artifact(path, size, expected_sha256=pin)), size
                    )
                    with self.assertRaises(ValidationError):
                        _read_artifact(path, size - 1)

    def test_only_native_result_gets_extra_capacity(self):
        from unittest.mock import patch
        from fse.archive import MAX_HYPEROPT_BYTES, manifest
        self.assertEqual(MAX_HYPEROPT_BYTES, 384 << 20)
        with (patch("fse.archive.MAX_ARTIFACT_BYTES", 4),
              patch("fse.archive.MAX_HYPEROPT_BYTES", 6),
              patch("fse.archive.MAX_BUNDLE_BYTES", 8)):
            raw = b"123456"
            self.assertEqual(manifest({"result/a.fthypt": raw}, "result")[0]["sha256"],
                             hashlib.sha256(raw).hexdigest())
            for name in ("inputs/a.fthypt", "result/a.log", "result/n/a.fthypt", "result/.fthypt"):
                with self.assertRaises(ValidationError):
                    manifest({name: raw}, name.split("/")[0])
            for files in ({"result/a.fthypt": raw + b"x"},
                          {"result/a.fthypt": raw, "result/log": b"abc"}):
                with self.assertRaises(ValidationError):
                    manifest(files, "result")

    def test_oversize_hyperopt_result_requires_explicit_collection(self):
        from fse.archive import MAX_HYPEROPT_BYTES
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "epochs.fthypt"
            size = MAX_ARTIFACT_BYTES + 1
            with path.open("wb") as stream:
                stream.truncate(size)
            with self.assertRaises(ValidationError):
                _read_artifact(path, MAX_HYPEROPT_BYTES)
            with self.assertRaises(ValidationError):
                _read_artifact(path, size - 1, hyperopt=True)
            with path.open("rb") as stream:
                pin = hashlib.file_digest(stream, "sha256").hexdigest()
            self.assertEqual(len(_read_artifact(path, size, hyperopt=True, expected_sha256=pin)), size)
            with path.open("wb") as stream:
                stream.truncate(MAX_HYPEROPT_BYTES + 1)
            with self.assertRaises(ValidationError):
                _read_artifact(path, MAX_BUNDLE_BYTES, hyperopt=True)

    def test_corruption_truncation_and_redirection(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder).resolve() / "output"
            pin = hashlib.sha256(b"abc").hexdigest()
            for raw in (b"ab", b"abd"):
                path.write_bytes(raw)
                with self.assertRaises(ValidationError):
                    _read_artifact(path, 3, expected_sha256=pin)
            with self.assertRaises(ValidationError):
                _read_artifact(path.parent, MAX_ARTIFACT_BYTES)
            alias = path.with_name("alias")
            try:
                alias.symlink_to(path)
            except OSError:
                return  # Windows can disallow symlinks for unprivileged accounts.
            with self.assertRaises(ValidationError):
                _read_artifact(alias, 3)
