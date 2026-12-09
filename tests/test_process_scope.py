"""Process tree ownership checks using actual detached Python launchers."""

import contextlib
import errno
import os
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from fse.process_scope import protect_tree, tree_alive

_LAUNCHER = """
import os
import subprocess
import sys

from fse.process_scope import protect_tree

protect_tree(sys.argv[1])
child = subprocess.Popen(
    [sys._base_executable if os.name == 'nt' else sys.executable,
     '-B', '-c', 'import time; time.sleep(20)'],
    stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    close_fds=True,
)
print(f'{os.getpid()} {os.getpgrp() if os.name != "nt" else 0} {child.pid}', flush=True)
try:
    sys.stdin.readline()
finally:
    if os.name != 'nt':
        child.terminate()
        child.wait(timeout=5)
"""


def _name(kind="native"):
    return f"{kind}-{uuid4()}"


def _environment():
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = src
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _start_detached(name):
    kwargs = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "env": _environment(),
        "close_fds": True,
    }
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen([sys.executable, "-B", "-c", _LAUNCHER, name], **kwargs)


class ProcessScopeTests(unittest.TestCase):
    def test_invalid_names_and_leaders_are_rejected(self):
        good = _name()
        for name in ("", "native", "analysis-test", "other-" + str(uuid4()),
                     "Local\\fse-" + good, good.upper(), good + "-extra", None, 17):
            with self.subTest(name=name), self.assertRaises(ValueError):
                tree_alive(name, os.getpid())
        for pid in (0, -1, 0x80000000, True, "2", None, 1.5):
            with self.subTest(pid=pid), self.assertRaises(ValueError):
                tree_alive(good, pid)
        with self.assertRaises(ValueError):
            protect_tree("bad-name")

    def test_detached_worker_owns_tree_and_exits(self):
        name = _name("analysis")
        worker = _start_detached(name)
        try:
            ready = worker.stdout.readline().strip()
            if not ready:
                self.fail(f"Detached worker failed before protection: {worker.stderr.read()}")
            worker_pid, group_id, descendant = map(int, ready.split())
            if os.name != "nt":
                self.assertEqual(worker_pid, worker.pid)
                self.assertEqual(group_id, worker_pid)
                self.assertEqual(os.getpgid(descendant), worker_pid)
            self.assertIs(tree_alive(name, worker.pid), True)
            # Windows virtualenv redirectors can have a different interpreter PID.
            self.assertIs(tree_alive(name, worker_pid), True)

            worker.stdin.write("exit\n")
            worker.stdin.flush()
            worker.wait(timeout=10)
            self.assertEqual(worker.returncode, 0, worker.stderr.read())
            for _ in range(60):
                if tree_alive(name, worker.pid) is False and tree_alive(name, worker_pid) is False:
                    break
                time.sleep(0.05)
            self.assertIs(tree_alive(name, worker.pid), False)
            self.assertIs(tree_alive(name, worker_pid), False)
            if os.name == "nt":
                # Closing the launcher's non-inheritable Job handle kills its child.
                absent_name = _name()
                for _ in range(60):
                    if tree_alive(absent_name, descendant) is False:
                        break
                    time.sleep(0.05)
                self.assertIs(tree_alive(absent_name, descendant), False)
        finally:
            if worker.poll() is None:
                if os.name != "nt":
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(worker.pid, signal.SIGKILL)
                else:
                    worker.stdin.close()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait(timeout=10)
            worker.stdin.close()
            worker.stdout.close()
            worker.stderr.close()

    @unittest.skipUnless(os.name == "posix", "POSIX-only group behavior")
    def test_posix_rejects_launcher_without_a_detached_group(self):
        command = (
            "from fse.process_scope import protect_tree; "
            "protect_tree(__import__('sys').argv[1])"
        )
        child = subprocess.run(
            [sys.executable, "-B", "-c", command, _name()],
            capture_output=True, text=True, env=_environment(), check=False,
        )
        self.assertNotEqual(child.returncode, 0)
        self.assertIn("detached process-group leader", child.stderr)

    @unittest.skipUnless(os.name == "posix", "POSIX-only killpg behavior")
    def test_posix_only_esrch_is_known_absence(self):
        name = _name()
        with patch("fse.process_scope.os.killpg", side_effect=PermissionError(errno.EPERM, "denied")):
            self.assertIsNone(tree_alive(name, 12345))
        with patch("fse.process_scope.os.killpg", side_effect=OSError(errno.EACCES, "denied")):
            self.assertIsNone(tree_alive(name, 12345))
        with patch("fse.process_scope.os.killpg", side_effect=ProcessLookupError(errno.ESRCH, "gone")):
            self.assertIs(tree_alive(name, 12345), False)

    @unittest.skipUnless(os.name == "nt", "Windows-only Job Object behavior")
    def test_windows_absent_job_falls_back_to_leader_liveness(self):
        name = _name()
        self.assertIs(tree_alive(name, os.getpid()), True)
        child = subprocess.Popen(
            [sys.executable, "-B", "-c", "import time; time.sleep(20)"],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        try:
            self.assertIs(tree_alive(name, child.pid), True)
        finally:
            child.terminate()
            child.wait(timeout=10)
        self.assertIs(tree_alive(name, child.pid), False)

    @unittest.skipUnless(os.name == "nt", "Windows-only Job Object behavior")
    def test_windows_empty_job_still_checks_the_leader(self):
        import fse.process_scope as scope

        name = _name()
        job = scope._kernel32.CreateJobObjectW(None, scope._windows_name(name))
        self.assertTrue(job)
        try:
            self.assertIs(tree_alive(name, os.getpid()), True)
        finally:
            scope._kernel32.CloseHandle(job)

    @unittest.skipUnless(os.name == "nt", "Windows-only Job Object behavior")
    def test_windows_inaccessible_leader_remains_unknown(self):
        import ctypes

        import fse.process_scope as scope

        def denied(*_args):
            ctypes.set_last_error(5)
            return None

        with patch.object(scope._kernel32, "OpenProcess", side_effect=denied):
            self.assertIsNone(tree_alive(_name(), os.getpid()))

    @unittest.skipUnless(os.name == "nt", "Windows-only Job Object behavior")
    def test_windows_refuses_a_second_owner_of_the_same_job(self):
        name = _name()
        worker = _start_detached(name)
        try:
            ready = worker.stdout.readline().strip()
            self.assertTrue(ready, "Detached worker did not report readiness")
            other = subprocess.run(
                [sys.executable, "-B", "-c",
                 "from fse.process_scope import protect_tree; import sys; protect_tree(sys.argv[1])", name],
                capture_output=True, text=True, env=_environment(), check=False,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            self.assertNotEqual(other.returncode, 0)
            self.assertIn("FileExistsError", other.stderr)
            self.assertIs(tree_alive(name, worker.pid), True)
        finally:
            if worker.poll() is None:
                worker.stdin.write("exit\n")
                worker.stdin.flush()
            worker.wait(timeout=10)
            worker.stdin.close()
            worker.stdout.close()
            worker.stderr.close()

    @unittest.skipUnless(os.name == "nt", "Windows-only Job Object behavior")
    def test_windows_assignment_failure_closes_the_new_job(self):
        import ctypes

        import fse.process_scope as scope

        name = _name()

        def denied(*_args):
            ctypes.set_last_error(5)
            return False

        with patch.object(scope._kernel32, "AssignProcessToJobObject", side_effect=denied), self.assertRaises(OSError):
            protect_tree(name)
        handle = scope._kernel32.OpenJobObjectW(scope._JOB_OBJECT_QUERY, False, scope._windows_name(name))
        if handle:
            scope._kernel32.CloseHandle(handle)
        self.assertFalse(handle, "A failed assignment must close its only Job handle")


if __name__ == "__main__":
    unittest.main()
