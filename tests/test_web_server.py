import base64
import contextlib
import io
import ipaddress
import json
import tempfile
import threading
import unittest
from http.server import HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from fse.spec import ValidationError
from fse.cli import main
from fse.web import _handler, _network_list, resolve_snapshot_root


class WebServerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "data"
        self.root.mkdir()
        (self.root / "jobs").mkdir()
        (self.root / "overview.json").write_text('{"schema_version":1}', encoding="utf-8")
        self.static = Path(self.temp.name) / "static"
        self.static.mkdir()
        (self.static / "index.html").write_text("viewer", encoding="utf-8")
        self.server = HTTPServer(("127.0.0.1", 0), _handler(
            self.root, self.static, b"viewer", b"test-password", (ipaddress.ip_network("127.0.0.0/8"),)
        ))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path, method="GET", authorized=True, snapshot=None):
        request = Request(self.url + path, method=method)
        if snapshot:
            request.add_header("X-FSE-Snapshot", snapshot)
        if authorized:
            token = base64.b64encode(b"viewer:test-password").decode("ascii")
            request.add_header("Authorization", "Basic " + token)
        return urlopen(request, timeout=2)

    def test_authentication_precedes_snapshot_read(self):
        with self.assertRaises(HTTPError) as error:
            self.request("/api/overview", authorized=False)
        self.assertEqual(error.exception.code, 401)
        with self.request("/api/overview") as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"schema_version", response.read())

    def test_only_allowlisted_get_routes_are_available(self):
        with self.assertRaises(HTTPError) as error:
            self.request("/api/overview", method="POST")
        self.assertEqual(error.exception.code, 405)
        with self.assertRaises(HTTPError) as error:
            self.request("/api/jobs/../../overview.json")
        self.assertEqual(error.exception.code, 404)

    def test_static_routes_are_allowlisted_and_job_parent_symlinks_are_rejected(self):
        with self.request("/") as response:
            self.assertEqual(response.read(), b"viewer")
        external = Path(self.temp.name) / "outside"
        external.mkdir()
        (external / "12345678-1234-4234-8234-123456789abc.json").write_text("secret", encoding="utf-8")
        (self.root / "jobs").rmdir()
        try:
            (self.root / "jobs").symlink_to(external, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are unavailable")
        with self.assertRaises(HTTPError) as error:
            self.request("/api/jobs/12345678-1234-4234-8234-123456789abc")
        self.assertEqual(error.exception.code, 404)

    def test_network_parser_rejects_unrestricted_cidr(self):
        with self.assertRaises(ValidationError):
            _network_list(["0.0.0.0/0"])
        self.assertEqual(str(_network_list(["192.168.1.0/24"])[0]), "192.168.1.0/24")

    def test_current_selects_release_per_api_request_and_legacy_mode_remains(self):
        legacy, release_id = resolve_snapshot_root(self.root)
        self.assertEqual(legacy, self.root.resolve())
        self.assertIsNone(release_id)
        releases = self.root / "releases"
        first = releases / "release-1"
        second = releases / "release-2"
        first.mkdir(parents=True)
        second.mkdir()
        for path, content in ((first, b'{"version":"first"}'), (second, b'{"version":"second"}')):
            (path / "overview.json").write_bytes(content)
        current = self.root / "CURRENT"
        current.write_bytes(b"release-1\n")
        with self.request("/api/overview") as response:
            self.assertEqual(response.headers["X-FSE-Snapshot"], "release-1")
            self.assertIn(b"first", response.read())
        temporary = self.root / "CURRENT.new"
        temporary.write_bytes(b"release-2\n")
        temporary.replace(current)
        with self.assertRaises(HTTPError) as stale:
            self.request("/api/jobs/45454545-a222-4be4-8db1-0e1417623381", snapshot="release-1")
        self.assertEqual(stale.exception.code, 409)
        with self.request("/api/overview") as response:
            self.assertIn(b"second", response.read())
        selected, selected_id = resolve_snapshot_root(self.root)
        self.assertEqual((selected, selected_id), (second.resolve(), "release-2"))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["web", "status", "--directory", str(self.root)]), 0)
        self.assertEqual(json.loads(output.getvalue())["snapshot_id"], "release-2")

    def test_invalid_current_fails_closed_for_api_and_cli_status(self):
        current = self.root / "CURRENT"
        current.write_bytes(b"../outside\n")
        with self.assertRaises(ValidationError):
            resolve_snapshot_root(self.root)
        with self.assertRaises(HTTPError) as error:
            self.request("/api/overview")
        self.assertEqual(error.exception.code, 503)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["web", "status", "--directory", str(self.root)]), 1)
        self.assertEqual(output.getvalue(), "")

    def test_current_must_be_regular_and_release_paths_cannot_be_symlinks(self):
        target = Path(self.temp.name) / "current-target"
        target.write_text("release-1", encoding="ascii")
        try:
            (self.root / "CURRENT").symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are unavailable")
        with self.assertRaises(ValidationError):
            resolve_snapshot_root(self.root)
        (self.root / "CURRENT").unlink()
        releases = self.root / "releases"
        releases.mkdir()
        outside = Path(self.temp.name) / "outside-release"
        outside.mkdir()
        try:
            (releases / "release-1").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Directory symlinks are unavailable")
        (self.root / "CURRENT").write_bytes(b"release-1")
        with self.assertRaises(ValidationError):
            resolve_snapshot_root(self.root)


if __name__ == "__main__":
    unittest.main()
