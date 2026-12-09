"""Bind a launch to a workspace and guard the handoff to its child process."""

from __future__ import annotations

import socket
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from .project import Project
from .spec import digest, encode_json

if TYPE_CHECKING:
    from .store import DispatchLease, Store


def workspace_hash(project: Project) -> str:
    identity = (project.root / project.config).stat()
    return digest(encode_json([str(project.id), socket.gethostname(), str(project.root),
                               identity.st_dev, identity.st_ino]))


@contextmanager
def staged_work(work: Path) -> Iterator[Path]:
    """Publish only a complete job directory. A concurrent publisher may win."""
    work.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=work.parent) as scratch:
        staging = Path(scratch) / work.name
        staging.mkdir(mode=0o700)
        yield staging
        try:
            staging.rename(work)
        except OSError:
            if not work.is_dir() or work.resolve() != work:
                raise


def mark_dispatch(path: Path, status: str) -> bool:
    try:
        with path.open("x", encoding="ascii") as marker:
            marker.write(status)
    except FileExistsError:
        return False
    return True


def dispatch_status(path: Path) -> str | None:
    try:
        with path.open("r", encoding="ascii") as marker:
            return marker.read(64)
    except FileNotFoundError:
        return None


def dispatched_process(status: str | None) -> int | None:
    if status is None or not status.startswith("started:"):
        return None
    value = status.removeprefix("started:")
    return int(value) if value.isascii() and value.isdecimal() and 0 < int(value) < 2**31 else None


def wait_for_process(process: subprocess.Popen[bytes], store: Store, job_id: str, stage: str,
                     binding: tuple[str, str]) -> int:
    lease = store.launch_lease(job_id, stage, binding)
    if lease is None:
        return process.wait()
    while True:
        try:
            return process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            store.renew_lease(job_id, stage, lease.lease_id)


def expired_dispatch(store: Store, job_id: str, stage: str, binding: tuple[str, str],
                     scope_name: str, marker: Path) -> DispatchLease | None:
    from .process_scope import tree_alive

    lease = store.launch_lease(job_id, stage, binding)
    if lease is None or not lease.expired:
        return None
    leaders = {lease.process_id}
    observed = dispatched_process(dispatch_status(marker))
    if observed is not None:
        leaders.add(observed)
    states = [tree_alive(scope_name, pid) for pid in leaders]
    if True in states:
        store.renew_lease(job_id, stage, lease.lease_id)
    return lease if all(state is False for state in states) else None
