"""Optional, bounded discovery projections stored separately from frozen task inputs."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit, urlunsplit

from .spec import ValidationError

STATES = {"computing", "researching", "discovering", "supplementing", "ready",
          "waiting_evidence", "blocked", "failed", "paused"}
COUNTERS = {
    "counts": ("ideas", "hypotheses", "ready"),
    "targets": ("ideas", "hypotheses", "ready"),
    "history": ("indexed", "blocked", "unresolved"),
    "usage": ("batches_24h", "max_batches_24h", "queries", "model_calls", "accepted_searches",
              "input_tokens", "cached_input_tokens", "output_tokens", "elapsed_seconds", "hyperopt_jobs"),
    "acceptance": ("handoffs", "changes", "seconds"),
}
LIMIT = 262144
SECRET = re.compile(r"(?i)(?:bearer\s|password|secret|access[_-]?token|api[_-]?key|://|[/\\](?:home|mnt|users|root|etc)/|[a-z]:[\\/]|\bsk-[\w-]{12,})")


def _txt(value, limit=200):
    if isinstance(value, str) and not SECRET.search(value):
        return " ".join(value.split())[:limit]
    return ""


def _date(value):
    try:
        if isinstance(value, str) and len(value) < 48:
            d = datetime.fromisoformat(value)
            if d.utcoffset() is not None:
                return d
    except (TypeError, ValueError, OverflowError):
        pass
    raise ValidationError("Expected a timezone-aware discovery timestamp.")


def _source(value):
    if not isinstance(value, str) or len(value) > 720 or re.search(r'[\s\\<>"\x00-\x1f]', value):
        return ""
    try:
        u = urlsplit(value)
        name = u.hostname or ""
        if (u.scheme != "https" or u.netloc.lower() != name or "." not in name or ".." in name
                or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}", name)
                or name.endswith((".local", ".internal", ".localhost", ".test", ".invalid"))
                or SECRET.search(u.path)):
            return ""
        try:
            ipaddress.ip_address(name)
            return ""
        except ValueError:
            return urlunsplit(("https", name, u.path, "", ""))
    except ValueError:
        return ""


def _count(x):
    return type(x) is int and 0 <= x <= 2**53 - 1


def _task(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name)
            or name.endswith(".") or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", name)):
        raise ValidationError("Unsafe discovery task name.")
    return name


def clean(value: dict, task: str | None = None) -> dict:
    """Validate identities and project an explicit allowlist. Never dereference external links."""
    if not isinstance(value, dict) or type(value.get("schema_version", 1)) is not int or value.get("schema_version", 1) != 1:
        raise ValidationError("Unsupported discovery projection.")
    task = _task(task if task is not None else value.get("task"))
    if value.get("task", task) != task:
        raise ValidationError("Discovery task mismatch.")
    out = {"task": task, "schema_version": 1}
    if "state" in value:
        if not isinstance(value["state"], str) or value["state"] not in STATES:
            raise ValidationError("Invalid discovery state.")
        out["state"] = value["state"]
    for key in ("updated_at", "next_check_at"):
        if value.get(key) is not None:
            out[key] = _date(value[key]).isoformat()
    if reason := _txt(value.get("reason"), 400):
        out["reason"] = reason
    for section, keys in COUNTERS.items():
        data = value.get(section)
        if not isinstance(data, dict):
            continue
        out[section] = {k: data[k] for k in keys if _count(data.get(k))}
        if section == "acceptance":
            for k in ("online", "novel_search", "reserves", "passed"):
                if type(data.get(k)) is bool:
                    out[section][k] = data[k]
        if section == "history" and isinstance(data.get("matches"), list):
            out[section]["matches"] = [s for x in data["matches"][:12] if (s := _txt(x, 140))]
    for section, fields in {"topics": ("name", "status", "reason"), "sources": ("title", "topic"),
                            "events": ("id", "kind", "status", "detail")}.items():
        items = value.get(section)
        if items is None:
            continue
        if not isinstance(items, list) or len(items) > 64:
            raise ValidationError("Discovery lists are bounded to 64 rows.")
        rows = []
        seen = {}
        for r in items:
            if not isinstance(r, dict):
                raise ValidationError("Malformed discovery row.")
            row = {k: s for k in fields if (s := _txt(r.get(k), 240))}
            if section == "topics" and _count(r.get("attempts")):
                row["attempts"] = r["attempts"]
            if section == "sources":
                row["url"] = _source(r.get("url"))
                if not row["url"] or not row.get("title"):
                    continue
            if "at" in r:
                row["at"] = _date(r["at"]).isoformat()
            if section == "events":
                key = row.get("id")
                if not key or not row.get("kind") or not row.get("at"):
                    raise ValidationError("Discovery event needs an ID, timestamp and kind.")
                if key in seen:
                    if seen[key] != row:
                        raise ValidationError("Conflicting event replay.")
                    continue
                seen[key] = row
            rows.append(row)
        out[section] = rows
    return out


def _path(root, task):
    root = Path(root).resolve(strict=True)
    p = root / ".fse" / "discovery" / (_task(task) + ".json")
    if p.resolve() != p or any(x.is_symlink() for x in (p, p.parent, p.parent.parent)):
        raise ValidationError("Refusing redirected discovery state.")
    return p


def status(root: Path, task: str) -> dict:
    p = _path(root, task)
    if not p.exists():
        return {}
    if not p.is_file() or p.stat().st_size > LIMIT:
        raise ValidationError("Invalid discovery file.")
    return clean(json.loads(p.read_bytes()), task)


@contextmanager
def _lock(p):
    if p.is_symlink() or p.resolve() != p:
        raise ValidationError("Redirected discovery lock.")
    with p.open("a+b") as fd:
        if os.name == "nt":
            import msvcrt
            fd.seek(0)
            msvcrt.locking(fd.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield


def publish(root: Path, task: str, value: dict) -> dict:
    """Serialize writers and publish a bounded replay window. Host owns durable event receipts."""
    p = _path(root, task)
    obj = clean(value, task)
    stamp = _date(obj.get("updated_at"))
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _lock(p.with_suffix(".lock")):
        old = status(root, task)
        events = {r["id"]: r for r in old.get("events", [])}
        for event in obj.get("events", []):
            if events.setdefault(event["id"], event) != event:
                raise ValidationError("Cannot replace a discovery event.")
        if events:
            obj["events"] = sorted(events.values(), key=lambda e: (_date(e["at"]), e["id"]))[-64:]
        if old == obj:
            return old
        if old and stamp <= _date(old.get("updated_at")):
            raise ValidationError("Stale or conflicting discovery snapshot.")
        raw = json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()
        if len(raw) > LIMIT:
            raise ValidationError("Discovery snapshot too large.")
        fd, tmp = tempfile.mkstemp(dir=p.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        finally:
            Path(tmp).unlink(missing_ok=True)
    return obj
