"""Transactional research state shared by the CLI and the MCP service."""

from __future__ import annotations

import hashlib
import sqlite3
import ssl
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4, uuid5

from .archive import CHUNK_BYTES, manifest
from .project import BACKENDS, Project, storage_plugins
from .spec import Spec, ValidationError, digest, encode_json, identifier, parse_json

ARCHIVE_SCHEMA_VERSION = 2
QUEUE_SCHEMA_VERSION = 3
DISPATCH_SCHEMA_VERSION = 4
SCHEMA_VERSION = 5
LEASE_SECONDS = 30
SCHEMA_LOCK = int.from_bytes(b"fse-init", "big")
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS fse_projects (
        project_id VARCHAR(36) PRIMARY KEY, name VARCHAR(63) NOT NULL, schema_version INTEGER NOT NULL,
        event_cursor BIGINT NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS fse_tasks (
        project_id VARCHAR(36) NOT NULL, task VARCHAR(63) NOT NULL,
        goal TEXT NOT NULL, contract_sha256 VARCHAR(64) NOT NULL, contract TEXT NOT NULL,
        PRIMARY KEY (project_id, task), FOREIGN KEY (project_id) REFERENCES fse_projects(project_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_jobs (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, task VARCHAR(63) NOT NULL,
        iteration INTEGER NOT NULL, state VARCHAR(32) NOT NULL, input_sha256 VARCHAR(64) NOT NULL,
        spec TEXT NOT NULL, prepared_at VARCHAR(40) NOT NULL,
        PRIMARY KEY (project_id, job_id), UNIQUE (project_id, task, iteration),
        FOREIGN KEY (project_id, task) REFERENCES fse_tasks(project_id, task)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_events (
        project_id VARCHAR(36) NOT NULL, "cursor" BIGINT NOT NULL, job_id VARCHAR(36) NOT NULL,
        kind VARCHAR(64) NOT NULL, created_at VARCHAR(40) NOT NULL,
        PRIMARY KEY (project_id, "cursor"),
        FOREIGN KEY (project_id, job_id) REFERENCES fse_jobs(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_chunks (
        project_id VARCHAR(36) NOT NULL, sha256 VARCHAR(64) NOT NULL, ordinal INTEGER NOT NULL,
        content BLOB NOT NULL, PRIMARY KEY (project_id, sha256, ordinal),
        FOREIGN KEY (project_id) REFERENCES fse_projects(project_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_artifacts (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, path_sha256 VARCHAR(64) NOT NULL,
        path TEXT NOT NULL, sha256 VARCHAR(64) NOT NULL, size_bytes BIGINT NOT NULL,
        PRIMARY KEY (project_id, job_id, path_sha256),
        FOREIGN KEY (project_id, job_id) REFERENCES fse_jobs(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_results (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, result_sha256 VARCHAR(64) NOT NULL,
        result TEXT NOT NULL, PRIMARY KEY (project_id, job_id),
        FOREIGN KEY (project_id, job_id) REFERENCES fse_jobs(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_analyses (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, analysis_id VARCHAR(64) NOT NULL,
        event_cursor BIGINT NOT NULL, report TEXT NOT NULL, PRIMARY KEY (project_id, job_id, analysis_id),
        FOREIGN KEY (project_id, job_id) REFERENCES fse_results(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_queue (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, profile VARCHAR(63) NOT NULL,
        queue_order BIGINT NOT NULL, PRIMARY KEY (project_id, job_id),
        FOREIGN KEY (project_id, job_id) REFERENCES fse_jobs(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_auto_analysis (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, attempt_id VARCHAR(36) NOT NULL,
        result_sha256 VARCHAR(64) NOT NULL, recipe_sha256 VARCHAR(64) NOT NULL,
        state VARCHAR(32) NOT NULL, analysis_id VARCHAR(64), failure VARCHAR(63),
        PRIMARY KEY (project_id, job_id), FOREIGN KEY (project_id, job_id) REFERENCES fse_results(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_dispatch (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, stage VARCHAR(16) NOT NULL,
        workspace_sha256 VARCHAR(64) NOT NULL, recipe_sha256 VARCHAR(64) NOT NULL,
        launched INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (project_id, job_id, stage),
        FOREIGN KEY (project_id, job_id) REFERENCES fse_jobs(project_id, job_id)
    )""",
    """CREATE TABLE IF NOT EXISTS fse_leases (
        project_id VARCHAR(36) NOT NULL, job_id VARCHAR(36) NOT NULL, stage VARCHAR(16) NOT NULL,
        lease_id VARCHAR(36) NOT NULL, process_id BIGINT NOT NULL, expires_epoch BIGINT NOT NULL,
        PRIMARY KEY (project_id, job_id, stage),
        FOREIGN KEY (project_id, job_id, stage) REFERENCES fse_dispatch(project_id, job_id, stage)
    )""",
)
JOB_FIELDS = "job_id, task, iteration, state, input_sha256, prepared_at"


class StoreError(ValidationError):
    """Research store is inaccessible or the requested write conflicts."""


@dataclass(frozen=True)
class DispatchLease:
    lease_id: str
    process_id: int
    expired: bool


def _lease_now() -> int:
    return int(datetime.now(UTC).timestamp())


@runtime_checkable
class ResearchStore(Protocol):
    """Operations every storage provider exposes to the CLI and MCP."""

    def initialize(self) -> None: ...
    def health(self) -> dict[str, Any]: ...
    def prepare(self, spec: Spec) -> dict[str, Any]: ...
    def tasks(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]: ...
    def task(self, task: str) -> dict[str, Any]: ...
    def job(self, job_id: str, *, include_spec: bool = False) -> dict[str, Any]: ...
    def events(self, *, after: int = 0, limit: int = 50) -> dict[str, Any]: ...


def open_store(project: Project) -> ResearchStore:
    if project.backend in BACKENDS:
        return Store(project)
    plugins = storage_plugins().select(name=project.backend)
    if len(plugins) != 1:
        raise StoreError("Install exactly one adapter for this project's database backend.")
    (plugin,) = plugins
    try:
        store = plugin.load()(project)
    except (ImportError, AttributeError, TypeError):
        raise StoreError("Could not load the configured database adapter.") from None
    if not isinstance(store, ResearchStore):
        raise StoreError("The configured database adapter does not implement the FSE storage contract.")
    return store


def _mysql_settings(dsn: str) -> dict[str, Any]:
    try:
        parts = urlsplit(dsn)
        options = parse_qs(parts.query, keep_blank_values=True, strict_parsing=True)
        if (
            parts.scheme != "mysql" or not parts.hostname or not parts.username or parts.fragment
            or not parts.path[1:] or "/" in parts.path[1:]
            or options.keys() - {"unix_socket", "ssl_ca"}
            or any(len(values) != 1 or not values[0] for values in options.values())
        ):
            raise ValueError
        settings = {
            "host": parts.hostname, "port": parts.port or 3306, "user": unquote(parts.username),
            "password": unquote(parts.password or ""), "database": unquote(parts.path[1:]),
        }
    except ValueError:
        raise StoreError("Use a MySQL URL containing a server, user, and database.") from None
    if "unix_socket" in options:
        if "ssl_ca" in options:
            raise StoreError("Choose a local MySQL socket or a verified TLS connection.")
        return {**settings, "unix_socket": options["unix_socket"][0], "ssl_disabled": True}
    ca = options.get("ssl_ca")
    return {**settings, "ssl": ssl.create_default_context(cafile=ca[0] if ca else None)}


class Store:
    def __init__(self, project: Project):
        self.project = project
        self.project_id = str(project.id)
        self.postgres = project.backend == "postgresql"
        self.mysql = project.backend == "mysql"

    def _query(self, db: Any, sql: str, *params: Any) -> Any:
        if self.mysql:
            cursor = db.cursor()
            cursor.execute(sql.replace("?", "%s"), params)
            return cursor
        return db.execute(sql.replace("?", "%s") if self.postgres else sql, params)

    @contextmanager
    def _sqlite(self, write: bool, create: bool) -> Iterator[sqlite3.Connection]:
        path = self.project.sqlite_path()
        if create:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        mode = "rwc" if create else "rw" if write else "ro"
        try:
            db = sqlite3.connect(f"{path.as_uri()}?mode={mode}", uri=True, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                with db:
                    yield db
            finally:
                db.close()
        except sqlite3.Error:
            raise StoreError("SQLite store unavailable. Check the state location and run fse init.") from None

    @contextmanager
    def _postgres(self, write: bool) -> Iterator[Any]:
        try:
            import psycopg
            from psycopg.rows import dict_row
            from psycopg.sql import SQL, Identifier
        except ImportError:
            raise StoreError("Install the postgres extra to use PostgreSQL.") from None
        try:
            with psycopg.connect(self.project.database_url(), row_factory=dict_row, connect_timeout=5) as db:
                if not write:
                    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                db.execute(SQL("SET LOCAL search_path TO {}, pg_catalog, pg_temp").format(
                    Identifier(self.project.postgres_schema or "fse")
                ))
                yield db
        except psycopg.Error:
            raise StoreError("PostgreSQL store unavailable. Check the connection, permissions and schema.") from None

    @contextmanager
    def _mysql(self, write: bool) -> Iterator[Any]:
        try:
            import pymysql
            from pymysql.cursors import DictCursor
        except ImportError:
            raise StoreError("Install the mysql extra to use MySQL.") from None
        try:
            options = _mysql_settings(self.project.database_url())
            with pymysql.connect(
                **options, connect_timeout=5, charset="utf8mb4", cursorclass=DictCursor, binary_prefix=True,
            ) as db:
                self._query(db, """SET SESSION sql_mode = CONCAT_WS(
                    ',', NULLIF(@@session.sql_mode, ''), 'ANSI_QUOTES'
                )""")
                self._query(db, "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                self._query(db, "START TRANSACTION" if write else "START TRANSACTION READ ONLY")
                yield db
                db.commit()
        except (pymysql.MySQLError, OSError, RuntimeError):
            raise StoreError("MySQL store unavailable. Check the connection, TLS, permissions and tables.") from None

    def _connection(self, *, write: bool = False, create: bool = False):
        if self.mysql:
            return self._mysql(write)
        return self._postgres(write) if self.postgres else self._sqlite(write, create)

    def _check(self, db: Any, *, lock: bool = False) -> Any:
        sql = "SELECT name, schema_version, event_cursor FROM fse_projects WHERE project_id=?"
        if lock and (self.postgres or self.mysql):
            sql += " FOR UPDATE"
        row = self._query(db, sql, self.project_id).fetchone()
        if row is None:
            raise StoreError("Project store is not initialized. Run fse init.")
        if row["schema_version"] not in range(1, SCHEMA_VERSION + 1) or row["name"] != self.project.name:
            raise StoreError("Project identity or database schema version does not match.")
        return row

    def initialize(self) -> None:
        with self._connection(write=True, create=True) as db:
            if self.postgres:
                from psycopg.sql import SQL, Identifier

                self._query(db, "SELECT pg_catalog.pg_advisory_xact_lock(?)", SCHEMA_LOCK)
                db.execute(SQL("CREATE SCHEMA IF NOT EXISTS {}").format(Identifier(self.project.postgres_schema or "fse")))
            for statement in SCHEMA:
                if self.postgres:
                    statement = statement.replace(" BLOB ", " BYTEA ")
                if self.mysql:
                    statement = statement.replace(" TEXT ", " LONGTEXT ").replace(" BLOB ", " MEDIUMBLOB ")
                    statement += " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin"
                self._query(db, statement)
            conflict = (
                "ON DUPLICATE KEY UPDATE project_id=project_id" if self.mysql
                else "ON CONFLICT (project_id) DO NOTHING"
            )
            self._query(
                db, "INSERT INTO fse_projects(project_id, name, schema_version) VALUES (?,?,?) "
                + conflict, self.project_id, self.project.name, SCHEMA_VERSION,
            )
            current = self._check(db, lock=True)
            if current["schema_version"] < SCHEMA_VERSION:
                self._query(db, "UPDATE fse_projects SET schema_version=? WHERE project_id=?",
                            SCHEMA_VERSION, self.project_id)

    def health(self) -> dict[str, Any]:
        with self._connection() as db:
            current = self._check(db)
        capabilities = ["prepare", "status", "events"]
        if current["schema_version"] >= ARCHIVE_SCHEMA_VERSION:
            capabilities.extend(["backtest", "archive", "analysis"])
        if current["schema_version"] >= QUEUE_SCHEMA_VERSION:
            capabilities.extend(["queue", "automatic_analysis"])
        if current["schema_version"] >= DISPATCH_SCHEMA_VERSION:
            capabilities.append("launch_recovery")
        if current["schema_version"] >= SCHEMA_VERSION:
            capabilities.append("dispatch_lease")
        return {
            "ready": True,
            "project": self.project.name,
            "project_id": self.project_id,
            "backend": self.project.backend,
            "schema_version": current["schema_version"],
            "capabilities": capabilities,
        }

    def _event(self, db: Any, cursor: int, job_id: str, kind: str, at: str) -> None:
        self._query(db, 'INSERT INTO fse_events(project_id, "cursor", job_id, kind, created_at) '
                    "VALUES (?,?,?,?,?)", self.project_id, cursor, job_id, kind, at)
        self._query(db, "UPDATE fse_projects SET event_cursor=? WHERE project_id=?", cursor, self.project_id)

    def prepare(self, spec: Spec) -> dict[str, Any]:
        contract_sha = digest(spec.contract)
        input_sha = digest(spec.snapshot)
        job_id = str(uuid5(self.project.id, encode_json([spec.task, spec.iteration, input_sha])))
        with self._connection(write=True) as db:
            project = self._check(db, lock=True)
            task = self._query(
                db, "SELECT contract_sha256 FROM fse_tasks WHERE project_id=? AND task=?",
                self.project_id, spec.task,
            ).fetchone()
            if task is None:
                self._query(
                    db, "INSERT INTO fse_tasks(project_id, task, goal, contract_sha256, contract) "
                    "VALUES (?,?,?,?,?)", self.project_id, spec.task, spec.goal, contract_sha, spec.contract,
                )
            elif task["contract_sha256"] != contract_sha:
                raise StoreError("The task contract is frozen. Register changed boundaries as a new task.")
            previous = self._query(
                db, f"SELECT {JOB_FIELDS} FROM fse_jobs WHERE project_id=? AND task=? AND iteration=?",
                self.project_id, spec.task, spec.iteration,
            ).fetchone()
            if previous is not None:
                if previous["input_sha256"] != input_sha:
                    raise StoreError("This iteration is frozen. Register the change in the next iteration.")
                return {**dict(previous), "reused": True}
            last = self._query(
                db, "SELECT COALESCE(MAX(iteration), 0) AS last_iteration FROM fse_jobs "
                "WHERE project_id=? AND task=?", self.project_id, spec.task,
            ).fetchone()
            if spec.iteration != last["last_iteration"] + 1:
                raise StoreError("Iterations must be registered in order starting at 1.")
            at = datetime.now(UTC).isoformat(timespec="microseconds")
            self._query(
                db, "INSERT INTO fse_jobs(project_id, job_id, task, iteration, state, input_sha256, spec, "
                "prepared_at) VALUES (?,?,?,?,'prepared',?,?,?)",
                self.project_id, job_id, spec.task, spec.iteration, input_sha, spec.snapshot, at,
            )
            self._event(db, project["event_cursor"] + 1, job_id, "job.prepared", at)
        return {"job_id": job_id, "task": spec.task, "iteration": spec.iteration, "state": "prepared",
                "input_sha256": input_sha, "prepared_at": at, "reused": False}

    def tasks(self, *, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        self._validate_page(limit, offset)
        with self._connection() as db:
            self._check(db)
            rows = self._query(
                db, "SELECT t.task, t.goal, t.contract_sha256, COUNT(j.job_id) AS iterations "
                "FROM fse_tasks AS t LEFT JOIN fse_jobs AS j "
                "ON j.project_id=t.project_id AND j.task=t.task WHERE t.project_id=? "
                "GROUP BY t.task, t.goal, t.contract_sha256 ORDER BY t.task LIMIT ? OFFSET ?",
                self.project_id, limit, offset,
            )
            return [dict(row) for row in rows]

    def task(self, task: str) -> dict[str, Any]:
        identifier(task, "task")
        with self._connection() as db:
            self._check(db)
            record = self._query(
                db, "SELECT task, goal, contract_sha256, contract FROM fse_tasks WHERE project_id=? AND task=?",
                self.project_id, task,
            ).fetchone()
            if record is None:
                raise StoreError("Task not found in this project.")
            jobs = self._query(
                db, f"SELECT {JOB_FIELDS} FROM fse_jobs WHERE project_id=? AND task=? ORDER BY iteration",
                self.project_id, task,
            )
            return {**dict(record), "contract": parse_json(record["contract"]),
                    "jobs": [dict(row) for row in jobs]}

    def job(self, job_id: str, *, include_spec: bool = False) -> dict[str, Any]:
        with self._connection() as db:
            self._check(db)
            record = dict(self._job(db, job_id, include_spec))
            if include_spec:
                record["spec"] = parse_json(record["spec"])
            return record

    def earlier_claims(self, job_id: str) -> Iterator[dict[str, Any]]:
        with self._connection() as db:
            self._check(db)
            rows = self._query(
                db, 'SELECT j.spec FROM fse_jobs j JOIN fse_events e '
                'ON j.project_id=e.project_id AND j.job_id=e.job_id '
                'JOIN fse_events anchor ON anchor.project_id=j.project_id '
                'WHERE j.project_id=? AND e.kind=\'job.claimed\' AND anchor.kind=\'job.prepared\' '
                'AND anchor.job_id=? AND e."cursor"<anchor."cursor"',
                self.project_id, job_id,
            )
            for row in rows:
                yield parse_json(row["spec"])

    def _job(self, db: Any, job_id: str, include_spec: bool = False) -> Any:
        fields = JOB_FIELDS + (", spec" if include_spec else "")
        row = self._query(db, f"SELECT {fields} FROM fse_jobs WHERE project_id=? AND job_id=?",
                          self.project_id, job_id).fetchone()
        if row is None:
            raise StoreError("Job not found in this project.")
        return row

    def _execution_schema(self, db: Any, *, write: bool = False, worker: bool = False) -> int:
        current = self._check(db, lock=write)
        required = QUEUE_SCHEMA_VERSION if worker else ARCHIVE_SCHEMA_VERSION
        if current["schema_version"] < required:
            raise StoreError("Run fse init to install the required execution tables in this existing store.")
        return int(current["event_cursor"])

    def _save_artifacts(self, db: Any, job_id: str, records: list[dict[str, Any]], files: Mapping[str, bytes]) -> None:
        for record in records:
            path, sha, size = record["path"], record["sha256"], record["size_bytes"]
            existing = self._query(db, "SELECT 1 FROM fse_chunks WHERE project_id=? AND sha256=? AND ordinal=0",
                                   self.project_id, sha).fetchone()
            if existing is None:
                content = files[path]
                for ordinal, offset in enumerate(range(0, max(size, 1), CHUNK_BYTES)):
                    self._query(db, "INSERT INTO fse_chunks(project_id, sha256, ordinal, content) VALUES (?,?,?,?)",
                                self.project_id, sha, ordinal, content[offset:offset + CHUNK_BYTES])
            self._query(db, "INSERT INTO fse_artifacts(project_id, job_id, path_sha256, path, sha256, size_bytes) "
                        "VALUES (?,?,?,?,?,?)", self.project_id, job_id, digest(encode_json(path)), path, sha, size)

    def _save_inputs(self, db: Any, job: Any, files: Mapping[str, bytes]) -> None:
        records = manifest(files, "inputs")
        frozen = {"inputs/" + item["path"]: item["sha256"] for item in parse_json(job["spec"])["inputs"]}
        if {row["path"]: row["sha256"] for row in records} != frozen:
            raise StoreError("Execution input bytes do not match the frozen job.")
        self._save_artifacts(db, job["job_id"], records, files)

    def _frozen_job(self, db: Any, job_id: str, input_sha256: str) -> Any:
        job = self._job(db, job_id, include_spec=True)
        if job["input_sha256"] != input_sha256 or digest(job["spec"]) != input_sha256:
            raise StoreError("The job specification no longer matches its frozen identity.")
        return job

    def _job_state(self, db: Any, cursor: int, job_id: str, state: str) -> None:
        self._query(db, "UPDATE fse_jobs SET state=? WHERE project_id=? AND job_id=?", state, self.project_id, job_id)
        self._event(db, cursor, job_id, f"job.{state}", datetime.now(UTC).isoformat(timespec="microseconds"))

    def _bind_dispatch(self, db: Any, job_id: str, stage: str, dispatch: tuple[str, str] | None) -> None:
        if dispatch is not None and self._check(db)["schema_version"] >= DISPATCH_SCHEMA_VERSION:
            self._query(db, "INSERT INTO fse_dispatch (project_id, job_id, stage, workspace_sha256, recipe_sha256) "
                            "VALUES (?,?,?,?,?)", self.project_id, job_id, stage, *dispatch)

    @contextmanager
    def dispatch_guard(self, job_id: str, stage: str, binding: tuple[str, str], *,
                       first: bool, reconcile: bool = False) -> Iterator[Callable[[int | None], None] | None]:
        """Serialize setup and launch against concurrent terminal archival."""
        with self._connection(write=True) as db:
            current = self._check(db, lock=True)
            claim = self._job(db, job_id) if stage == "native" else self._analysis_attempt(db, job_id)
            allowed = False
            if claim is not None and claim["state"] == "claimed":
                if current["schema_version"] < DISPATCH_SCHEMA_VERSION:
                    allowed = first
                else:
                    row = self._query(db, "SELECT workspace_sha256, recipe_sha256, launched FROM fse_dispatch "
                                          "WHERE project_id=? AND job_id=? AND stage=?",
                                      self.project_id, job_id, stage).fetchone()
                    allowed = (row is not None and (reconcile or not row["launched"])
                               and (row["workspace_sha256"], row["recipe_sha256"]) == binding)

            def confirm_launch(process_id: int | None = None) -> None:
                if current["schema_version"] >= DISPATCH_SCHEMA_VERSION:
                    self._query(db, "UPDATE fse_dispatch SET launched=1 WHERE project_id=? AND job_id=? AND stage=?",
                                self.project_id, job_id, stage)
                if current["schema_version"] >= SCHEMA_VERSION and process_id is not None:
                    self._query(db, "INSERT INTO fse_leases(project_id, job_id, stage, lease_id, process_id, expires_epoch) "
                                    "VALUES (?,?,?,?,?,?)", self.project_id, job_id, stage, str(uuid4()), process_id,
                                _lease_now() + LEASE_SECONDS)

            yield confirm_launch if allowed else None

    def launch_lease(self, job_id: str, stage: str, binding: tuple[str, str]) -> DispatchLease | None:
        with self._connection() as db:
            if self._check(db)["schema_version"] < SCHEMA_VERSION:
                return None
            row = self._query(db, "SELECT l.lease_id, l.process_id, l.expires_epoch FROM fse_leases l "
                                  "JOIN fse_dispatch d ON l.project_id=d.project_id AND l.job_id=d.job_id AND l.stage=d.stage "
                                  "WHERE l.project_id=? AND l.job_id=? AND l.stage=? AND d.workspace_sha256=? "
                                  "AND d.recipe_sha256=?", self.project_id, job_id, stage, *binding).fetchone()
            if row is None:
                return None
            return DispatchLease(row["lease_id"], int(row["process_id"]), int(row["expires_epoch"]) <= _lease_now())

    def renew_lease(self, job_id: str, stage: str, lease_id: str) -> None:
        with self._connection(write=True) as db:
            self._check(db, lock=True)
            claim = self._job(db, job_id) if stage == "native" else self._analysis_attempt(db, job_id)
            if claim is not None and claim["state"] == "claimed":
                self._query(db, "UPDATE fse_leases SET expires_epoch=? WHERE project_id=? AND job_id=? AND stage=? "
                                "AND lease_id=?", _lease_now() + LEASE_SECONDS, self.project_id, job_id, stage, lease_id)

    def _check_expired_lease(self, db: Any, job_id: str, stage: str, lease_id: str) -> None:
        if self._check(db)["schema_version"] < SCHEMA_VERSION:
            raise StoreError("This attempt has no recoverable process lease.")
        row = self._query(db, "SELECT expires_epoch FROM fse_leases WHERE project_id=? AND job_id=? "
                              "AND stage=? AND lease_id=?", self.project_id, job_id, stage, lease_id).fetchone()
        if row is None or row["expires_epoch"] > _lease_now():
            raise StoreError("The process lease changed during recovery.")

    def claim_backtest(self, job_id: str, input_sha256: str, files: Mapping[str, bytes], *,
                       dispatch: tuple[str, str] | None = None) -> bool:
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True) + 1
            job = self._frozen_job(db, job_id, input_sha256)
            if job["state"] != "prepared":
                return False
            self._save_inputs(db, job, files)
            self._bind_dispatch(db, job_id, "native", dispatch)
            self._job_state(db, cursor, job_id, "claimed")
        return True

    def _profile(self, db: Any, job_id: str) -> str | None:
        row = self._query(db, "SELECT profile FROM fse_queue WHERE project_id=? AND job_id=?",
                          self.project_id, job_id).fetchone()
        return str(row["profile"]) if row is not None else None

    def queued_profile(self, job_id: str) -> str | None:
        with self._connection() as db:
            self._execution_schema(db, worker=True)
            return self._profile(db, job_id)

    def enqueue(self, job_id: str, input_sha256: str, profile: str, files: Mapping[str, bytes]) -> dict[str, Any]:
        identifier(profile, "worker profile")
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True, worker=True) + 1
            job = self._frozen_job(db, job_id, input_sha256)
            current = self._profile(db, job_id)
            if current == profile:
                return {"job_id": job_id, "state": job["state"], "profile": profile, "reused": True}
            if current is not None or job["state"] != "prepared":
                raise StoreError("The job already belongs to an execution route.")
            self._save_inputs(db, job, files)
            self._query(db, "INSERT INTO fse_queue(project_id, job_id, profile, queue_order) VALUES (?,?,?,?)",
                        self.project_id, job_id, profile, cursor)
            self._job_state(db, cursor, job_id, "queued")
        return {"job_id": job_id, "state": "queued", "profile": profile, "reused": False}

    def claim_queued(self, job_id: str, input_sha256: str, profile: str, *,
                     dispatch: tuple[str, str] | None = None) -> bool:
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True, worker=True) + 1
            job = self._frozen_job(db, job_id, input_sha256)
            if self._profile(db, job_id) != profile:
                raise StoreError("The job belongs to a different worker profile.")
            if job["state"] != "queued":
                return False
            active = self._query(db, "SELECT 1 FROM fse_queue q JOIN fse_jobs j "
                                 "ON q.project_id=j.project_id AND q.job_id=j.job_id "
                                 "WHERE q.project_id=? AND q.profile=? AND j.state='claimed' LIMIT 1",
                                 self.project_id, profile).fetchone()
            if active is not None:
                return False
            self._bind_dispatch(db, job_id, "native", dispatch)
            self._job_state(db, cursor, job_id, "claimed")
        return True

    def next_queued(self, profile: str, *, analysis: bool = False) -> str | None:
        with self._connection() as db:
            self._execution_schema(db, worker=True)
            sql = ("SELECT q.job_id FROM fse_queue q JOIN fse_jobs j "
                   "ON q.project_id=j.project_id AND q.job_id=j.job_id ")
            if analysis:
                sql += ("LEFT JOIN fse_auto_analysis a ON q.project_id=a.project_id AND q.job_id=a.job_id "
                        "WHERE q.project_id=? AND q.profile=? AND j.state='completed' "
                        "AND (a.state IS NULL OR a.state='claimed') ORDER BY q.queue_order LIMIT 1")
            else:
                sql += ("WHERE q.project_id=? AND q.profile=? AND j.state IN ('queued','claimed') "
                        "ORDER BY CASE WHEN j.state='claimed' THEN 0 ELSE 1 END, q.queue_order LIMIT 1")
            row = self._query(db, sql, self.project_id, profile).fetchone()
            return str(row["job_id"]) if row is not None else None

    def finish_backtest(self, job_id: str, input_sha256: str, success: bool,
                        metadata: dict[str, Any], files: Mapping[str, bytes], *,
                        expired_lease: str | None = None) -> dict[str, Any]:
        records = manifest(files, "result")
        if not records:
            raise StoreError("The original native result evidence is required.")
        state = "completed" if success else "failed"
        result = {"job_id": job_id, "input_sha256": input_sha256, "state": state, "validated": success,
                  "native": metadata, "artifacts": records}
        encoded = encode_json(result)
        sha = digest(encoded)
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True) + 1
            job = self._job(db, job_id, include_spec=True)
            if job["input_sha256"] != input_sha256 or digest(job["spec"]) != input_sha256:
                raise StoreError("Native evidence is bound to another input identity.")
            if job["state"] in {"completed", "failed"}:
                saved = self._result(db, job_id)
                if saved is None or saved["result_sha256"] != sha:
                    raise StoreError("A different result was already archived for this job.")
                return saved
            if job["state"] != "claimed":
                raise StoreError("The job has no execution claim.")
            if expired_lease is not None:
                if success:
                    raise StoreError("A lost native dispatch can only be recorded as a failure.")
                self._check_expired_lease(db, job_id, "native", expired_lease)
            self._save_artifacts(db, job_id, records, files)
            self._query(db, "INSERT INTO fse_results(project_id, job_id, result_sha256, result) VALUES (?,?,?,?)",
                        self.project_id, job_id, sha, encoded)
            self._job_state(db, cursor, job_id, state)
        return {**result, "result_sha256": sha}

    def _result(self, db: Any, job_id: str) -> dict[str, Any] | None:
        row = self._query(db, "SELECT result_sha256, result FROM fse_results WHERE project_id=? AND job_id=?",
                          self.project_id, job_id).fetchone()
        if row is None:
            return None
        if digest(row["result"]) != row["result_sha256"]:
            raise StoreError("Archived result metadata failed SHA-256 verification.")
        return {**parse_json(row["result"]), "result_sha256": row["result_sha256"]}

    def result(self, job_id: str) -> dict[str, Any]:
        with self._connection() as db:
            self._execution_schema(db)
            job = self._job(db, job_id)
            result = self._result(db, job_id)
            if result is None:
                return {"job_id": job_id, "state": job["state"], "input_sha256": job["input_sha256"], "result": None}
            rows = self._query(db, "SELECT analysis_id, event_cursor FROM fse_analyses "
                               "WHERE project_id=? AND job_id=? ORDER BY event_cursor DESC LIMIT 50",
                               self.project_id, job_id)
            data = {**result, "analyses": [dict(row) for row in rows]}
            if self._check(db)["schema_version"] >= QUEUE_SCHEMA_VERSION:
                attempt = self._analysis_attempt(db, job_id)
                if attempt is not None:
                    data["automatic_analysis"] = {key: attempt[key] for key in ("attempt_id", "state", "analysis_id", "failure")}
            return data

    def _record_analysis(self, db: Any, cursor: int, job_id: str, report: dict[str, Any]) -> dict[str, Any]:
        encoded = encode_json(report)
        analysis_id = digest(encoded)
        job = self._job(db, job_id)
        result = self._result(db, job_id)
        if (result is None or report["input_sha256"] != job["input_sha256"]
                or report["result_sha256"] != result["result_sha256"]):
            raise StoreError("Analysis must identify the job's verified input and result hashes.")
        existing = self._query(db, "SELECT event_cursor FROM fse_analyses "
                               "WHERE project_id=? AND job_id=? AND analysis_id=?",
                               self.project_id, job_id, analysis_id).fetchone()
        if existing is not None:
            return {"analysis_id": analysis_id, "event_cursor": existing["event_cursor"], "reused": True}
        self._query(db, "INSERT INTO fse_analyses(project_id, job_id, analysis_id, event_cursor, report) "
                    "VALUES (?,?,?,?,?)", self.project_id, job_id, analysis_id, cursor, encoded)
        self._event(db, cursor, job_id, "analysis.recorded", datetime.now(UTC).isoformat(timespec="microseconds"))
        return {"analysis_id": analysis_id, "event_cursor": cursor, "reused": False}

    def record_analysis(self, job_id: str, report: dict[str, Any]) -> dict[str, Any]:
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True) + 1
            return self._record_analysis(db, cursor, job_id, report)

    def _analysis_attempt(self, db: Any, job_id: str) -> Any:
        return self._query(db, "SELECT attempt_id, result_sha256, recipe_sha256, state, analysis_id, failure "
                           "FROM fse_auto_analysis WHERE project_id=? AND job_id=?",
                           self.project_id, job_id).fetchone()

    def claim_auto_analysis(self, job_id: str, profile: str, recipe_sha256: str, *,
                            workspace_sha256: str | None = None) -> dict[str, Any]:
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True, worker=True) + 1
            if self._profile(db, job_id) != profile:
                raise StoreError("Only the configured worker route can claim automatic analysis.")
            result = self._result(db, job_id)
            if result is None or result["validated"] is not True or result["state"] != "completed":
                raise StoreError("Automatic analysis requires a verified completed result.")
            existing = self._analysis_attempt(db, job_id)
            if existing is not None:
                if existing["result_sha256"] != result["result_sha256"]:
                    raise StoreError("The automatic analysis belongs to another result.")
                if existing["state"] == "claimed" and existing["recipe_sha256"] != recipe_sha256:
                    raise StoreError("Restore the claimed analysis recipe before reconciling this attempt.")
                return {**dict(existing), "acquired": False}
            attempt_id = str(uuid4())
            self._query(db, "INSERT INTO fse_auto_analysis "
                        "(project_id, job_id, attempt_id, result_sha256, recipe_sha256, state) "
                        "VALUES (?,?,?,?,?,'claimed')",
                        self.project_id, job_id, attempt_id, result["result_sha256"], recipe_sha256)
            if workspace_sha256 is not None:
                self._bind_dispatch(db, job_id, "analysis", (workspace_sha256, recipe_sha256))
            self._event(db, cursor, job_id, "analysis.claimed", datetime.now(UTC).isoformat(timespec="microseconds"))
        return {"attempt_id": attempt_id, "recipe_sha256": recipe_sha256, "state": "claimed", "acquired": True}

    def finish_auto_analysis(self, job_id: str, attempt_id: str, *, report: dict[str, Any] | None,
                             failure: str | None, expired_lease: str | None = None) -> dict[str, Any]:
        if (report is None) == (failure is None):
            raise StoreError("Automatic analysis must have one terminal outcome.")
        if failure is not None:
            identifier(failure, "analysis failure")
        state = "completed" if report is not None else "failed"
        analysis_id = digest(encode_json(report)) if report is not None else None
        with self._connection(write=True) as db:
            cursor = self._execution_schema(db, write=True, worker=True) + 1
            current = self._analysis_attempt(db, job_id)
            if current is None or current["attempt_id"] != attempt_id:
                raise StoreError("Automatic analysis receipt belongs to another attempt.")
            if current["state"] != "claimed":
                if (state, analysis_id, failure) != (current["state"], current["analysis_id"], current["failure"]):
                    raise StoreError("A different automatic analysis outcome is already stored.")
                return dict(current)
            if expired_lease is not None:
                if state != "failed":
                    raise StoreError("A lost analysis dispatch can only be recorded as a failure.")
                self._check_expired_lease(db, job_id, "analysis", expired_lease)
            if report is not None:
                self._record_analysis(db, cursor, job_id, report)
            else:
                self._event(db, cursor, job_id, "analysis.failed", datetime.now(UTC).isoformat(timespec="microseconds"))
            self._query(db, "UPDATE fse_auto_analysis SET state=?, analysis_id=?, failure=? "
                        "WHERE project_id=? AND job_id=?", state, analysis_id, failure, self.project_id, job_id)
            return {**dict(current), "state": state, "analysis_id": analysis_id, "failure": failure}

    def analysis(self, job_id: str, analysis_id: str) -> dict[str, Any]:
        with self._connection() as db:
            self._execution_schema(db)
            row = self._query(db, "SELECT report, event_cursor FROM fse_analyses "
                              "WHERE project_id=? AND job_id=? AND analysis_id=?",
                              self.project_id, job_id, analysis_id).fetchone()
            if row is None or digest(row["report"]) != analysis_id:
                raise StoreError("Analysis was not found or failed SHA-256 verification.")
            return {"analysis_id": analysis_id, "event_cursor": row["event_cursor"], "report": parse_json(row["report"])}

    def _artifacts(self, db: Any, job_id: str) -> list[dict[str, Any]]:
        self._job(db, job_id)
        rows = self._query(db, "SELECT path, sha256, size_bytes FROM fse_artifacts "
                           "WHERE project_id=? AND job_id=?", self.project_id, job_id)
        return sorted((dict(row) for row in rows), key=lambda row: row["path"])

    def archive(self, job_id: str) -> list[dict[str, Any]]:
        with self._connection() as db:
            self._execution_schema(db)
            return self._artifacts(db, job_id)

    def evidence(self, job_id: str) -> Iterator[tuple[dict[str, Any], bytes]]:
        with self._connection() as db:
            self._execution_schema(db)
            job = self._job(db, job_id, include_spec=True)
            records = self._artifacts(db, job_id)
            if not records:
                raise StoreError("This job has no archived evidence.")
            if digest(job["spec"]) != job["input_sha256"]:
                raise StoreError("Frozen specification failed SHA-256 verification.")
            saved = self._result(db, job_id)
            inputs = {"inputs/" + item["path"]: item["sha256"] for item in parse_json(job["spec"])["inputs"]}
            archived_inputs = {row["path"]: row["sha256"] for row in records if row["path"].startswith("inputs/")}
            archived_results = [row for row in records if not row["path"].startswith("inputs/")]
            if inputs != archived_inputs or archived_results != (saved["artifacts"] if saved else []):
                raise StoreError("Archived references do not match the frozen inputs and result.")
            for record in records:
                rows = self._query(db, "SELECT content FROM fse_chunks WHERE project_id=? AND sha256=? ORDER BY ordinal",
                                   self.project_id, record["sha256"])
                content = b"".join(bytes(row["content"]) for row in rows)
                if len(content) != record["size_bytes"] or hashlib.sha256(content).hexdigest() != record["sha256"]:
                    raise StoreError("Archived bytes failed SHA-256 verification.")
                yield record, content

    def events(self, *, after: int = 0, limit: int = 50) -> dict[str, Any]:
        self._validate_page(limit, after)
        with self._connection() as db:
            self._check(db)
            rows = self._query(
                db, 'SELECT "cursor", kind, job_id, created_at FROM fse_events '
                'WHERE project_id=? AND "cursor">? ORDER BY "cursor" LIMIT ?',
                self.project_id, after, limit,
            )
            events = [dict(row) for row in rows]
            return {"events": events, "next_cursor": events[-1]["cursor"] if events else after}

    @staticmethod
    def _validate_page(limit: int, offset: int) -> None:
        if not (1 <= limit <= 200 and 0 <= offset <= 2**63 - 1):
            raise ValidationError("Use a page size of 1–200 and a nonnegative cursor or offset.")
