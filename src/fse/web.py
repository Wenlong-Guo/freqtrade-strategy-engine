"""Authenticated TLS-only, GET-only viewer for exported FSE snapshots."""

from __future__ import annotations

import base64
import binascii
import hmac
import ipaddress
import os
import re
import ssl
import stat
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .spec import ValidationError
from .web_export import MAX_WEB_FILE_BYTES

_JOB_ID = re.compile(r"[0-9a-fA-F-]{36}\Z")
_RELEASE_ID = re.compile(rb"[a-z0-9-]{1,64}\n?\Z")
_ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
           "/index.html": ("index.html", "text/html; charset=utf-8"),
           "/app.js": ("app.js", "text/javascript; charset=utf-8"),
           "/style.css": ("style.css", "text/css; charset=utf-8"),
           "/icon.svg": ("icon.svg", "image/svg+xml")}


def _credentials(path: Path) -> bytes:
    try:
        raw = path.read_bytes()
    except OSError:
        raise ValidationError("Cannot read the web password file.") from None
    if len(raw) > 4096 or b"\n" in raw.rstrip(b"\r\n") or b"\0" in raw:
        raise ValidationError("Password file must contain one line of at most 4096 bytes.")
    password = raw.rstrip(b"\r\n")
    if not password:
        raise ValidationError("Password file is empty.")
    return password


def _network_list(values: list[str]) -> tuple[ipaddress._BaseNetwork, ...]:
    try:
        networks = tuple(ipaddress.ip_network(value, strict=True) for value in values)
    except ValueError:
        raise ValidationError("Each --allow-network value must be an IP address or CIDR network.") from None
    if any(network.prefixlen == 0 for network in networks):
        raise ValidationError("An unrestricted network allowlist is not permitted.")
    return networks


def resolve_snapshot_root(directory: Path) -> tuple[Path, str | None]:
    """Resolve the current immutable release, or the legacy root snapshot."""
    try:
        root = directory.expanduser().resolve(strict=True)
        if not root.is_dir():
            raise OSError
        current = root / "CURRENT"
        try:
            info = current.lstat()
        except FileNotFoundError:
            return root, None
        if not stat.S_ISREG(info.st_mode):
            raise OSError
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(current, flags)
        try:
            if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                raise OSError
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                raw_id = stream.read(66)
        finally:
            os.close(descriptor)
        if len(raw_id) > 65 or not _RELEASE_ID.fullmatch(raw_id):
            raise OSError
        release_id = raw_id[:-1].decode("ascii") if raw_id.endswith(b"\n") else raw_id.decode("ascii")
        releases = root / "releases"
        release = releases / release_id
        releases_info = releases.lstat()
        release_info = release.lstat()
        if (not stat.S_ISDIR(releases_info.st_mode) or not stat.S_ISDIR(release_info.st_mode)
                or releases.resolve(strict=True) != releases or release.resolve(strict=True).parent != releases):
            raise OSError
        return release, release_id
    except (OSError, UnicodeError, RuntimeError):
        raise ValidationError("Current web snapshot is invalid or unavailable.") from None


def serve(directory: Path, *, host: str, port: int, username: str, password_file: Path,
          certfile: Path, keyfile: Path, allow_network: list[str]) -> None:
    """Serve only the static viewer and JSON snapshot over verified TLS."""
    if not username or ":" in username or any(ord(char) < 32 for char in username):
        raise ValidationError("Username must be nonempty and cannot contain ':' or control characters.")
    password = _credentials(password_file)
    networks = _network_list(allow_network)
    try:
        bind_ip = ipaddress.ip_address(host)
    except ValueError:
        raise ValidationError("Bind host must be a literal IP address.") from None
    if not bind_ip.is_loopback and not networks:
        raise ValidationError("Remote binding requires at least one explicit --allow-network.")
    if not 1 <= port <= 65535:
        raise ValidationError("Port must be between 1 and 65535.")
    root = directory.expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValidationError("Web data directory must be a directory.")
    static_root = Path(__file__).with_name("web_static").resolve()
    handler = _handler(root, static_root, username.encode("utf-8"), password, networks)
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    try:
        context.load_cert_chain(certfile=str(certfile), keyfile=str(keyfile))
    except (OSError, ssl.SSLError):
        server.server_close()
        raise ValidationError("Cannot load the TLS certificate and private key.") from None
    server.socket = context.wrap_socket(server.socket, server_side=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()


def _json_file(path: Path, parent: Path) -> bytes | None:
    try:
        if path.is_symlink() or parent.is_symlink() or path.resolve(strict=True).parent != parent.resolve(strict=True):
            return None
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(path, flags)
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_WEB_FILE_BYTES:
                return None
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                data = stream.read(MAX_WEB_FILE_BYTES + 1)
            return data if len(data) <= MAX_WEB_FILE_BYTES else None
        finally:
            os.close(descriptor)
    except OSError:
        return None


def _handler(root: Path, static_root: Path, username: bytes, password: bytes,
             networks: tuple[ipaddress._BaseNetwork, ...]) -> type[BaseHTTPRequestHandler]:
    class ViewerHandler(BaseHTTPRequestHandler):
        server_version = "FSE-Web"
        sys_version = ""

        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status: HTTPStatus, body: bytes, content_type: str, snapshot_id: str | None = None) -> None:
            self.send_response(status)
            if snapshot_id:
                self.send_header("X-FSE-Snapshot", snapshot_id)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _authorized(self) -> bool:
            try:
                address = ipaddress.ip_address(self.client_address[0])
            except ValueError:
                return False
            if not (address.is_loopback or any(address.version == net.version and address in net for net in networks)):
                self._send(HTTPStatus.FORBIDDEN, b"Forbidden\n", "text/plain; charset=utf-8")
                return False
            header = self.headers.get("Authorization", "")
            try:
                scheme, token = header.split(" ", 1)
                decoded = base64.b64decode(token, validate=True) if scheme.lower() == "basic" else b""
                supplied_user, supplied_password = decoded.split(b":", 1)
            except (ValueError, binascii.Error):
                supplied_user, supplied_password = b"", b""
            if not (hmac.compare_digest(supplied_user, username)
                    and hmac.compare_digest(supplied_password, password)):
                self.send_response(HTTPStatus.UNAUTHORIZED)
                self.send_header("WWW-Authenticate", 'Basic realm="FSE viewer", charset="UTF-8"')
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            return True

        def do_GET(self) -> None:
            if not self._authorized():
                return
            raw_path = urlsplit(self.path).path
            try:
                request_path = unquote(raw_path, errors="strict")
            except (UnicodeError, ValueError):
                self._send(HTTPStatus.BAD_REQUEST, b"Bad request\n", "text/plain; charset=utf-8")
                return
            if request_path == "/api/overview":
                try:
                    snapshot_root, snapshot_id = resolve_snapshot_root(root)
                except ValidationError:
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Snapshot unavailable\n", "text/plain; charset=utf-8")
                    return
                data = _json_file(snapshot_root / "overview.json", snapshot_root)
                if data is None:
                    self._send(HTTPStatus.NOT_FOUND, b"Not found\n", "text/plain; charset=utf-8")
                else:
                    self._send(HTTPStatus.OK, data, "application/json; charset=utf-8", snapshot_id)
                return
            prefix = "/api/jobs/"
            if request_path.startswith(prefix):
                job_id = request_path[len(prefix):]
                if not _JOB_ID.fullmatch(job_id) or "/" in job_id or "\\" in job_id:
                    self._send(HTTPStatus.NOT_FOUND, b"Not found\n", "text/plain; charset=utf-8")
                    return
                try:
                    snapshot_root, snapshot_id = resolve_snapshot_root(root)
                except ValidationError:
                    self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Snapshot unavailable\n", "text/plain; charset=utf-8")
                    return
                expected = self.headers.get("X-FSE-Snapshot")
                if expected is not None and expected != snapshot_id:
                    self._send(HTTPStatus.CONFLICT, b"Refresh the overview.\n", "text/plain; charset=utf-8")
                    return
                data = _json_file(snapshot_root / "jobs" / f"{job_id}.json", snapshot_root / "jobs")
                if data is None:
                    self._send(HTTPStatus.NOT_FOUND, b"Not found\n", "text/plain; charset=utf-8")
                else:
                    self._send(HTTPStatus.OK, data, "application/json; charset=utf-8", snapshot_id)
                return
            asset = _ASSETS.get(request_path)
            if asset is None:
                self._send(HTTPStatus.NOT_FOUND, b"Not found\n", "text/plain; charset=utf-8")
                return
            filename, content_type = asset
            data = _json_file(static_root / filename, static_root)
            if data is None:
                self._send(HTTPStatus.SERVICE_UNAVAILABLE, b"Viewer assets unavailable\n", "text/plain; charset=utf-8")
                return
            self._send(HTTPStatus.OK, data, content_type)

        def _read_only(self) -> None:
            self._send(HTTPStatus.METHOD_NOT_ALLOWED, b"GET only\n", "text/plain; charset=utf-8")

        do_POST = _read_only
        do_PUT = _read_only
        do_PATCH = _read_only
        do_DELETE = _read_only
        do_OPTIONS = _read_only
        do_HEAD = _read_only

    return ViewerHandler
