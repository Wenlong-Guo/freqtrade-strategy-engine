import os
import sqlite3
import ssl
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stderr, redirect_stdout
from importlib.metadata import EntryPoint, EntryPoints
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

from fse.cli import main
from fse.execution import verify_archive
from fse.project import BACKEND_GROUP, Project
from fse.spec import Spec, ValidationError, digest, encode_json, parse_json
from fse.store import SCHEMA, Store, StoreError, _mysql_settings, open_store


def task(iteration=1, **changes):
    return {
        "schema_version": 1,
        "task": "experiment",
        "goal": "Test a risk control",
        "baseline": {"version": "stable-a", "sha256": "a" * 64},
        "scope": {"include": ["Entry"], "exclude": ["Exits"]},
        "constraints": {"pairs": ["EXAMPLE/QUOTE"]},
        "gates": [{"metric": "drawdown", "source": "mark_to_market", "unit": "ratio",
                   "op": "<=", "threshold": 0.123}],
        "loop": {"max_iterations": 3},
        "iteration": iteration,
        "hypothesis": f"Test run {iteration}",
        "candidate": {"version": f"variant-{iteration}", "entrypoint": "Candidate", "parameters": {"p": 2}},
        "execution": {"kind": "backtest", "engine": "freqtrade", "options": {"phase": "train"}},
        "inputs": [{"role": "strategy", "path": "candidate.py"}],
        **changes,
    }


class StoreTests(unittest.TestCase):
    backend = "sqlite"

    def setUp(self):
        workspace = self.enterContext(TemporaryDirectory())
        self.root = Path(workspace) / "my-strategy"
        self.root.mkdir()
        self.project = Project.create(self.root, None, self.backend)
        self.store = Store(self.project)
        self.store.initialize()
        self.source = self.root / "candidate.py"
        self.source.write_bytes(b"class Candidate: pass\n")

    def spec(self, iteration=1, **changes):
        return Spec.freeze(encode_json(task(iteration, **changes)).encode("ascii"), self.root.resolve())

    def test_concurrent_prepare_and_reopen(self):
        first = self.spec()
        self.assertEqual({p.name for p in self.root.iterdir()}, {".fse", "candidate.py"})
        with ThreadPoolExecutor(max_workers=6) as pool:
            attempts = list(pool.map(lambda _: self.store.prepare(first), range(8)))
        self.assertEqual(sum(not item["reused"] for item in attempts), 1)
        ids = {item["job_id"] for item in attempts}
        self.assertEqual(len(ids), 1)
        restarted = Store(Project.load(self.root))
        job = restarted.job(ids.pop(), include_spec=True)
        self.assertEqual(digest(encode_json(job["spec"])), job["input_sha256"])
        self.assertEqual(restarted.events()["next_cursor"], 1)
        self.assertEqual(restarted.events(after=1)["events"], [])
        self.assertEqual(restarted.tasks()[0]["iterations"], 1)

    def test_frozen_boundary_loop_and_rollback(self):
        with self.assertRaisesRegex(StoreError, "in order"):
            self.store.prepare(self.spec(2))
        self.assertEqual(self.store.tasks(), [])
        first = self.store.prepare(self.spec())
        with self.assertRaisesRegex(StoreError, "contract is frozen"):
            self.store.prepare(self.spec(2, goal="Changed goal"))
        self.source.write_bytes(b"class Candidate: value = 2\n")
        with self.assertRaisesRegex(StoreError, "iteration is frozen"):
            self.store.prepare(self.spec())
        second = self.store.prepare(self.spec(2))
        self.assertNotEqual(first["job_id"], second["job_id"])
        self.assertEqual([row["iteration"] for row in self.store.task("experiment")["jobs"]], [1, 2])
        with self.assertRaisesRegex(ValidationError, "loop budget"):
            self.spec(4)
        other = self.spec(
            task="other-strategy", baseline={"version": "2024-04", "sha256": "b" * 64},
            constraints={"pairs": ["DIFFERENT/QUOTE"], "timeframe": "4h"},
            gates=[{"metric": "profit_factor", "source": "native_trades", "unit": "ratio",
                    "op": ">=", "threshold": 1.1}],
        )
        self.assertEqual(self.store.prepare(other)["state"], "prepared")

    def test_project_isolation_and_init_retry(self):
        self.store.initialize()
        config_path = self.root / ".fse/fse.json"
        config = config_path.read_bytes()
        self.assertEqual(Project.create(self.root, None, self.backend).id, self.project.id)
        self.assertEqual(config_path.read_bytes(), config)
        if self.backend != "sqlite":
            self.project.remember_database_url()
            with patch.dict(os.environ, {"FSE_DATABASE_URL": ""}):
                self.assertTrue(open_store(Project.load(self.root)).health()["ready"])
        job = self.store.prepare(self.spec())
        other = self.root.parent / "different"
        other.mkdir()
        separate = Store(Project.create(other, None, self.backend))
        separate.initialize()
        with self.assertRaisesRegex(StoreError, "not found"):
            separate.job(job["job_id"])
        self.assertEqual(separate.tasks(), [])

    def test_archive_and_analysis_after_concurrent_claim(self):
        source = b"# raw text\r\n"
        self.source.write_bytes(source)
        registered = self.store.prepare(self.spec())
        job, sha = registered["job_id"], registered["input_sha256"]
        inputs = {"inputs/candidate.py": source}
        with self.assertRaisesRegex(StoreError, "do not match"):
            self.store.claim_backtest(job, sha, {"inputs/candidate.py": b"changed"})
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: self.store.claim_backtest(job, sha, inputs), range(6)))
        self.assertEqual(sum(claims), 1)
        self.assertEqual(self.store.result(job)["state"], "claimed")
        native = {"result/result.zip": bytes(range(256)) * 2049, "result/native.log": b""}
        # A new store instance archives the original bytes after the execution caller is gone.
        reopened = Store(Project.load(self.root))
        saved = reopened.finish_backtest(job, sha, True, {"exit_code": 0}, native)
        self.assertEqual(reopened.finish_backtest(job, sha, True, {"exit_code": 0}, native), saved)
        with self.assertRaisesRegex(StoreError, "different result"):
            reopened.finish_backtest(job, sha, True, {"exit_code": 1}, native)
        self.source.unlink()
        restored = self.root / "restored"
        self.assertTrue(verify_archive(reopened, job, restored)["verified"])
        self.assertEqual({name: (restored / name).read_bytes() for name in inputs | native}, inputs | native)
        with self.assertRaisesRegex(ValidationError, "new output directory"):
            verify_archive(reopened, job, restored)
        report = {"input_sha256": sha, "result_sha256": saved["result_sha256"],
                  "summary": "A repeatable observation", "findings": {"group": "example"}}
        with self.assertRaisesRegex(StoreError, "must identify"):
            reopened.record_analysis(job, {**report, "result_sha256": "0" * 64})
        saved_analysis = reopened.record_analysis(job, report)
        self.assertTrue(reopened.record_analysis(job, report)["reused"])
        self.assertEqual(reopened.analysis(job, saved_analysis["analysis_id"])["report"], report)
        self.assertEqual([event["kind"] for event in reopened.events()["events"]],
                         ["job.prepared", "job.claimed", "job.completed", "analysis.recorded"])

    def test_queued_inputs_and_automatic_analysis_are_claimed_once(self):
        first = self.store.prepare(self.spec())
        second = self.store.prepare(self.spec(2))
        files = {"inputs/candidate.py": self.source.read_bytes()}
        def submit(_):
            return self.store.enqueue(first["job_id"], first["input_sha256"], "worker", files)

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(not row["reused"] for row in pool.map(submit, range(6))), 1)
        self.store.enqueue(second["job_id"], second["input_sha256"], "worker", files)
        job, sha = first["job_id"], first["input_sha256"]
        self.source.unlink()
        reopened = Store(Project.load(self.root))
        self.assertEqual(reopened.next_queued("worker"), job)
        self.assertIsNone(reopened.next_queued("elsewhere"))
        with self.assertRaisesRegex(StoreError, "different worker"):
            reopened.claim_queued(job, sha, "elsewhere")
        self.assertEqual({row["path"]: raw for row, raw in reopened.evidence(job)}, files)
        dispatch = ("c" * 64, "d" * 64)
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: reopened.claim_queued(job, sha, "worker", dispatch=dispatch), range(6)))
        self.assertEqual(sum(claims), 1)
        with reopened.dispatch_guard(job, "native", dispatch, first=False) as confirm:
            self.assertIsNotNone(confirm)
            assert confirm is not None
            confirm(None)
        with reopened.dispatch_guard(job, "native", dispatch, first=False) as confirm:
            self.assertIsNone(confirm)
        self.assertFalse(reopened.claim_queued(second["job_id"], second["input_sha256"], "worker"))
        self.assertIsNone(reopened.next_queued("worker", analysis=True))
        saved = reopened.finish_backtest(job, sha, True, {"exit_code": 0}, {"result/native.log": b"proof"})
        self.assertEqual(reopened.next_queued("worker"), second["job_id"])
        self.assertEqual(reopened.next_queued("worker", analysis=True), job)
        with ThreadPoolExecutor(max_workers=4) as pool:
            attempts = list(pool.map(lambda _: reopened.claim_auto_analysis(job, "worker", "c" * 64), range(6)))
        self.assertEqual(sum(row["acquired"] for row in attempts), 1)
        attempt_ids = {row["attempt_id"] for row in attempts}
        self.assertEqual(len(attempt_ids), 1)
        report = {"input_sha256": sha, "result_sha256": saved["result_sha256"], "summary": "Checked", "findings": {}}
        attempt = attempt_ids.pop()
        terminal = reopened.finish_auto_analysis(job, attempt, report=report, failure=None)
        self.assertEqual(reopened.finish_auto_analysis(job, attempt, report=report, failure=None), terminal)
        self.assertEqual(reopened.analysis(job, terminal["analysis_id"])["report"], report)
        self.assertIsNone(reopened.next_queued("worker", analysis=True))
        self.assertEqual([row["kind"] for row in reopened.events()["events"] if row["job_id"] == job],
                         ["job.prepared", "job.queued", "job.claimed", "job.completed", "analysis.claimed",
                          "analysis.recorded"])


@unittest.skipUnless(os.environ.get("FSE_TEST_POSTGRES") == "1", "requires a disposable PostgreSQL database")
class PostgresTests(StoreTests):
    backend = "postgresql"


@unittest.skipUnless(os.environ.get("FSE_TEST_MYSQL") == "1", "requires a disposable MySQL database")
class MysqlTests(StoreTests):
    backend = "mysql"


def demo_adapter(project: Project) -> Store:
    return Store(project)


class InputAndCliTests(unittest.TestCase):
    def test_mysql_tcp_uses_a_verified_default_tls_context(self):
        connection = _mysql_settings("mysql://example@database.invalid/research")
        scope = connection["ssl"]
        self.assertIsInstance(scope, ssl.SSLContext)
        self.assertTrue(scope.check_hostname)
        self.assertEqual(scope.verify_mode, ssl.CERT_REQUIRED)

    def test_rejects_bad_file_references_and_numbers(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            (root / "candidate.py").write_bytes(b"testing")
            for item in (
                {"role": "strategy", "path": "../candidate.py"},
                {"role": "strategy", "path": "candidate.py", "sha256": "a" * 64},
            ):
                raw = encode_json(task(inputs=[item])).encode("ascii")
                with self.assertRaises(ValidationError):
                    Spec.freeze(raw, root)
            raw = encode_json(task()).replace("0.123", "0.123456789012345678901")
            spec = Spec.freeze(raw.encode("ascii"), root)
            self.assertIn("0.123456789012345678901", spec.snapshot)
            for raw in ('{"key":1,"key":2}', '{"key":NaN}'):
                with self.assertRaises(ValidationError):
                    parse_json(raw)

    def test_cli_scaffolds_one_file_and_never_shows_dsn(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "project"
            root.mkdir()
            state = Path(temp) / "state"
            settings = {"FSE_STATE_DIR": str(state), "FSE_DATABASE_URL": "unprinted-test-value"}
            with patch.dict(os.environ, settings), redirect_stdout(StringIO()) as out:
                self.assertEqual(main(["--project", str(root), "init"]), 0)
                self.assertEqual(main(["--project", str(root), "doctor"]), 0)
            self.assertEqual({p.name for p in root.iterdir()}, {".fse"})
            self.assertEqual({p.name for p in (root / ".fse").iterdir()}, {"fse.json", ".gitignore", "state.sqlite3"})
            self.assertFalse(state.exists())
            self.assertNotIn(settings["FSE_DATABASE_URL"], out.getvalue())
            self.assertIn(".fse/fse.json", out.getvalue())
            with redirect_stderr(StringIO()) as err:
                self.assertEqual(main(["--project", str(root), "prepare", "--file", "missing-input"]), 1)
            self.assertNotIn("missing-input", err.getvalue())

    def test_private_profile_remembers_alias_and_resolves_without_session_env(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            alias = "EXAMPLE_DATABASE_CONNECTION"
            value = "test-only-connection-value"
            with patch.dict(os.environ, {alias: value}):
                project = Project.create(root, "my-project", "mysql", alias)
                project.remember_database_url()
            with patch.dict(os.environ, {alias: ""}):
                loaded = Project.load(root)
                self.assertEqual(loaded.database_env, alias)
                self.assertEqual(loaded.database_url(), value)
            config = (root / ".fse/fse.json").read_text(encoding="utf-8")
            self.assertNotIn(value, config)
            self.assertIn("/database.url\n", (root / ".fse/.gitignore").read_text(encoding="utf-8"))
            self.assertNotIn("state.sqlite3", {p.name for p in (root / ".fse").iterdir()})

    def test_legacy_config_and_state_keep_the_existing_job(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            project_id = uuid4()
            (root / "fse.json").write_text(encode_json({
                "schema_version": 1, "project": "old-project", "id": str(project_id), "backend": "sqlite",
            }), encoding="utf-8")
            (root / "candidate.py").write_text("class Candidate: pass\n", encoding="utf-8")
            state = root / "old-state"
            with patch.dict(os.environ, {"FSE_STATE_DIR": str(state)}):
                legacy = Store(Project.load(root))
                legacy.initialize()
                saved = legacy.prepare(Spec.freeze(encode_json(task()).encode("ascii"), root.resolve()))
                reopened = open_store(Project.create(root, None, None))
                self.assertEqual(reopened.job(saved["job_id"])["input_sha256"], saved["input_sha256"])
            self.assertTrue((state / f"{project_id}.sqlite3").is_file())
            self.assertFalse((root / ".fse/state.sqlite3").exists())

    def test_init_adds_archive_tables_without_renumbering_existing_jobs(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            project = Project.create(root, "existing-project", "sqlite")
            with closing(sqlite3.connect(project.sqlite_path())) as db, db:
                for statement in SCHEMA[:4]:
                    db.execute(statement)
                db.execute("INSERT INTO fse_projects(project_id,name,schema_version) VALUES (?,?,1)",
                           (str(project.id), project.name))
            source = b"class Candidate: pass\n"
            (root / "candidate.py").write_bytes(source)
            store = Store(project)
            spec = Spec.freeze(encode_json(task()).encode("ascii"), root)
            registered = store.prepare(spec)
            job, sha = registered["job_id"], registered["input_sha256"]
            self.assertNotIn("archive", store.health()["capabilities"])
            store.initialize()
            self.assertIn("archive", store.health()["capabilities"])
            self.assertEqual(store.prepare(spec)["job_id"], job)
            self.assertEqual(store.events()["next_cursor"], 1)
            self.assertTrue(store.claim_backtest(job, sha, {"inputs/candidate.py": source}))

    def test_installed_backend_is_discoverable_and_persisted(self):
        plugin = EntryPoint(name="demo", value=f"{__name__}:demo_adapter", group=BACKEND_GROUP)
        with TemporaryDirectory() as temp, patch("fse.project.entry_points", return_value=EntryPoints([plugin])):
            root = Path(temp)
            with redirect_stdout(StringIO()):
                self.assertEqual(main(["--project", temp, "init", "--backend", "demo"]), 0)
            reopened = Project.load(root)
            self.assertEqual(reopened.backend, "demo")
            self.assertTrue(open_store(reopened).health()["ready"])


if __name__ == "__main__":
    unittest.main()
