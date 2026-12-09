"""Project configuration and private state locations."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from importlib.metadata import EntryPoints, entry_points
from pathlib import Path
from uuid import UUID, uuid4

from .spec import ValidationError, encode_json, exact_object, identifier, parse_json

WORKSPACE = ".fse"
CONFIG_NAME = "fse.json"
WORKER_FILE = "worker.json"
DATABASE_FILE = "database.url"
SQLITE_FILE = "state.sqlite3"
DEFAULT_DATABASE_ENV = "FSE_DATABASE_URL"
BACKENDS = ("sqlite", "postgresql", "mysql")
BACKEND_GROUP = "fse.storage.v1"
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
IGNORE_LINES = (f"/{DATABASE_FILE}", f"/{SQLITE_FILE}*", f"/{WORKER_FILE}", "/private/", "/work/")


def storage_plugins() -> EntryPoints:
    return entry_points(group=BACKEND_GROUP)


def available_backends() -> tuple[str, ...]:
    custom = {entry.name for entry in storage_plugins()} - set(BACKENDS)
    return (*BACKENDS, *sorted(custom))


def _workspace_file(root: Path, name: str) -> Path:
    path = root.resolve() / WORKSPACE / name
    if path.resolve() != path:
        raise ValidationError("FSE workspace files must resolve inside the project's .fse directory.")
    return path


def _database_env(backend: str, value: str | None) -> str | None:
    if backend == "sqlite":
        if value is not None:
            raise ValidationError("SQLite uses the workspace state file.")
        return None
    if value is None:
        return DEFAULT_DATABASE_ENV
    if not isinstance(value, str) or not ENV_NAME.fullmatch(value):
        raise ValidationError("Use a valid environment variable name for the database connection.")
    return value


def _postgres_schema(backend: str, value: str | None) -> str | None:
    if value is None:
        return None
    if (backend != "postgresql" or not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value)
            or value.startswith("pg_") or value in {"information_schema", "public"}):
        raise ValidationError("Choose a dedicated lowercase PostgreSQL schema name.")
    return value


def _uuid(value: str) -> str:
    try:
        canonical = str(UUID(value))
    except (AttributeError, TypeError, ValueError):
        raise ValidationError("Use a canonical UUID.") from None
    if canonical != value:
        raise ValidationError("Use a canonical UUID.")
    return canonical


@dataclass(frozen=True)
class Project:
    root: Path
    name: str
    id: UUID
    backend: str
    database_env: str | None = None
    legacy: bool = False
    postgres_schema: str | None = None

    @classmethod
    def load(cls, root: Path) -> Project:
        path = _workspace_file(root, CONFIG_NAME)
        legacy = not path.exists()
        if legacy:
            path = root / CONFIG_NAME
        if not path.is_file():
            raise ValidationError("Project configuration missing. Run fse init first.")
        fields: tuple[str, ...] = ("schema_version", "project", "id", "backend")
        data = parse_json(path.read_bytes())
        if not legacy:
            fields += ("database_env",)
            if isinstance(data, dict) and "postgres_schema" in data:
                fields += ("postgres_schema",)
        data = exact_object(data, *fields)
        version = 1 if legacy else 2
        if type(data["schema_version"]) is not int or data["schema_version"] != version:
            raise ValidationError("Unsupported project schema_version")
        backend = identifier(data["backend"], "backend")
        try:
            project_id = UUID(data["id"])
        except (AttributeError, TypeError, ValueError):
            raise ValidationError("Invalid project UUID") from None
        return cls(
            root, identifier(data["project"], "project"), project_id, backend,
            _database_env(backend, data.get("database_env")), legacy, _postgres_schema(backend, data.get("postgres_schema")),
        )

    @classmethod
    def create(
        cls, root: Path, name: str | None, backend: str | None, database_env: str | None = None,
        postgres_schema: str | None = None,
    ) -> Project:
        path = _workspace_file(root, CONFIG_NAME)
        if not path.exists() and not (root / CONFIG_NAME).exists():
            suggested = re.sub(r"[^a-z0-9_-]+", "-", root.name.lower()).strip("-_")[:63]
            label = identifier(name if name is not None else suggested or "strategy", "project")
            chosen = identifier(backend or "sqlite", "backend")
            if chosen not in available_backends():
                raise ValidationError("Unsupported storage backend")
            env_name = _database_env(chosen, database_env)
            schema = _postgres_schema(chosen, postgres_schema)
            cls._protect_local_files(root)
            try:
                stream = path.open("x", encoding="utf-8", newline="\n")
            except FileExistsError:
                pass
            else:
                with stream:
                    stream.write(encode_json({
                        "schema_version": 2, "project": label, "id": str(uuid4()),
                        "backend": chosen, "database_env": env_name,
                        **({"postgres_schema": schema} if schema is not None else {}),
                    }) + "\n")
        project = cls.load(root)
        if (
            (name is not None and name != project.name)
            or (backend is not None and backend != project.backend)
            or (database_env is not None and database_env != project.database_env)
            or (postgres_schema is not None and postgres_schema != project.postgres_schema)
        ):
            raise ValidationError("Existing project settings differ from the requested initialization")
        if not project.legacy:
            cls._protect_local_files(root)
        return project

    @property
    def config(self) -> str:
        return CONFIG_NAME if self.legacy else f"{WORKSPACE}/{CONFIG_NAME}"

    @staticmethod
    def _protect_local_files(root: Path) -> None:
        ignore = _workspace_file(root, ".gitignore")
        ignore.parent.mkdir(mode=0o700, exist_ok=True)
        existing = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
        missing = [line for line in IGNORE_LINES if line not in existing.splitlines()]
        if missing:
            with ignore.open("a", encoding="utf-8", newline="\n") as stream:
                stream.write(("\n" if existing and not existing.endswith("\n") else "") + "\n".join(missing) + "\n")

    def work_path(self, job_id: str, *, create_parent: bool = False) -> Path:
        path = _workspace_file(self.root, f"work/{_uuid(job_id)}")
        if create_parent:
            self._protect_local_files(self.root)
            path.parent.mkdir(mode=0o700, exist_ok=True)
        return path

    def analysis_work_path(self, job_id: str, attempt_id: str) -> Path:
        return _workspace_file(self.root, f"work/analysis/{_uuid(job_id)}/{_uuid(attempt_id)}")

    def worker_settings_path(self) -> Path:
        return _workspace_file(self.root, WORKER_FILE)

    def database_url(self) -> str:
        if self.database_env is None:
            raise ValidationError("SQLite uses the workspace state file.")
        path = _workspace_file(self.root, DATABASE_FILE)
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if not value:
                raise ValidationError("The private .fse/database.url file is empty.")
            return value
        value = os.environ.get(self.database_env, "").strip()
        if not value:
            raise ValidationError("Set the configured database environment variable or save a private connection.")
        return value

    def remember_database_url(self) -> None:
        if self.database_env is None:
            raise ValidationError("SQLite uses the workspace state file.")
        value = self.database_url()
        path = _workspace_file(self.root, DATABASE_FILE)
        self._protect_local_files(self.root)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(value + "\n")

    def sqlite_path(self) -> Path:
        if not self.legacy:
            return _workspace_file(self.root, SQLITE_FILE)
        override = os.environ.get("FSE_STATE_DIR")
        if override:
            state = Path(override).expanduser()
        elif os.name == "nt" and os.environ.get("LOCALAPPDATA"):
            state = Path(os.environ["LOCALAPPDATA"]) / "fse"
        else:
            state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "fse"
        if not state.is_absolute():
            raise ValidationError("The SQLite state directory must be absolute")
        return state.resolve() / f"{self.id}.sqlite3"
