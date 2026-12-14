"""Identity and portable paths for archived research evidence."""

from __future__ import annotations

import hashlib
import ntpath
import re
from collections.abc import Mapping
from pathlib import PureWindowsPath
from typing import Any

from .spec import ValidationError

CHUNK_BYTES = 256 * 1024
MAX_ARTIFACT_BYTES = 256 * 2**20
MAX_HYPEROPT_BYTES = 384 * 2**20
MAX_BUNDLE_BYTES = 512 * 2**20
INVALID_COMPONENT = re.compile(r'[<>:"\\|?*\x00-\x1f]')
WINDOWS_RESERVED = getattr(ntpath, "isreserved", None)


def _reserved(part: str) -> bool:
    if WINDOWS_RESERVED is not None:
        return bool(WINDOWS_RESERVED(part))
    return PureWindowsPath(part).is_reserved()


def artifact_limit(path: str, group: str) -> int:
    """Only a direct, named Hyperopt result may use the larger single-file allowance."""
    if group == "result" and re.fullmatch(r"result/[^/]+\.fthypt", path):
        return MAX_HYPEROPT_BYTES
    return MAX_ARTIFACT_BYTES


def manifest(files: Mapping[str, bytes], group: str) -> list[dict[str, Any]]:
    paths: set[str] = set()
    directories: set[str] = set()
    records = []
    if sum(map(len, files.values())) > MAX_BUNDLE_BYTES or any(
        len(content) > artifact_limit(path, group) for path, content in files.items()
    ):
        raise ValidationError("Archive exceeds the input or result bundle capacity.")
    for path, content in sorted(files.items()):
        parts = path.split("/")
        if len(parts) < 2 or parts[0] != group or any(
            not part or part in {".", ".."} or part.endswith((".", " "))
            or INVALID_COMPONENT.search(part) or _reserved(part)
            for part in parts
        ):
            raise ValidationError("An archive path is not portable inside its artifact group.")
        key = path.casefold()
        parents = {"/".join(parts[:index]).casefold() for index in range(1, len(parts))}
        if key in paths or key in directories or parents & paths:
            raise ValidationError("Archive paths conflict on a case-insensitive filesystem.")
        paths.add(key)
        directories.update(parents)
        records.append({"path": path, "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()})
    return records
