import os
from pathlib import Path
import subprocess
import sys

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
import pytest
from sqlalchemy import create_engine, inspect, text

from app.core.config import settings
from app.db import init_db as init_db_module
from app.db.session import Base
import app.models  # noqa: F401


BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
EXPECTED_APP_TABLES = {
    "datasets",
    "analysis_jobs",
    "trained_models",
    "alerts",
    "investigations",
    "investigation_notes",
    "investigation_alerts",
}


def _run_alembic(database_url: str, *args: str, app_env: str = "development"):
    environment = os.environ.copy()
    environment["APP_ENV"] = app_env
    environment["DATABASE_URL"] = database_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), *args],
        cwd=BACKEND_DIR,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )


def _alembic_revisions(engine) -> list[str]:
    with engine.connect() as conn:
        return [
            row[0]
            for row in conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        ]


def test_initial_migration_creates_schema_commits_revision_and_is_idempotent(tmp_path):
    database_path = (tmp_path / "empty-migration-test.db").resolve()
    database_url = f"sqlite:///{database_path.as_posix()}"

    first = _run_alembic(database_url, "upgrade", "head")
    assert first.returncode == 0, f"First upgrade failed: {first.stderr}"

    engine = create_engine(database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert (EXPECTED_APP_TABLES | {"alembic_version"}).issubset(tables)

        expected_head = init_db_module.get_expected_alembic_head()
        assert _alembic_revisions(engine) == [expected_head]

        with engine.connect() as conn:
            mc = MigrationContext.configure(conn, opts={"compare_type": True})
            assert compare_metadata(mc, Base.metadata) == []
    finally:
        engine.dispose()

    second = _run_alembic(database_url, "upgrade", "head")
    assert second.returncode == 0, f"Repeated upgrade failed: {second.stderr}"

    engine = create_engine(database_url)
    try:
        assert _alembic_revisions(engine) == [init_db_module.get_expected_alembic_head()]
    finally:
        engine.dispose()


def test_initial_migration_rejects_non_empty_unversioned_database(tmp_path):
    database_path = (tmp_path / "unversioned-existing.db").resolve()
    database_url = f"sqlite:///{database_path.as_posix()}"

    engine = create_engine(database_url)
    try:
        Base.metadata.create_all(bind=engine)
    finally:
        engine.dispose()

    result = _run_alembic(database_url, "upgrade", "head")
    assert result.returncode != 0
    assert "only supports an empty database schema" in result.stderr

    # Read-only inspection via alembic current should still succeed.
    current = _run_alembic(database_url, "current")
    assert current.returncode == 0

    engine = create_engine(database_url)
    try:
        tables = set(inspect(engine).get_table_names())
        assert EXPECTED_APP_TABLES.issubset(tables)
        assert "alembic_version" not in tables
    finally:
        engine.dispose()


def test_initial_migration_rejects_database_with_existing_view(tmp_path):
    database_path = (tmp_path / "view-only.db").resolve()
    database_url = f"sqlite:///{database_path.as_posix()}"

    engine = create_engine(database_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE VIEW existing_view AS SELECT 1 AS ok"))
    finally:
        engine.dispose()

    result = _run_alembic(database_url, "upgrade", "head")
    assert result.returncode != 0
    assert "only supports an empty database schema" in result.stderr


@pytest.mark.parametrize(
    "database_url",
    [
        "sqlite:///:memory:",
        "postgresql+psycopg://user:password@db.example.test:5432/netsentinel",
    ],
)
def test_initial_migration_offline_sql_generation(database_url):
    app_env = "production" if database_url.startswith("postgresql") else "development"
    result = _run_alembic(database_url, "upgrade", "head", "--sql", app_env=app_env)
    assert result.returncode == 0, f"Offline SQL failed: {result.stderr}"
    sql_output = result.stdout
    for table_name in EXPECTED_APP_TABLES:
        assert f"CREATE TABLE {table_name}" in sql_output
    assert "INSERT INTO alembic_version" in sql_output


def test_init_db_refuses_production_and_non_sqlite(tmp_path, monkeypatch):
    database_url = f"sqlite:///{(tmp_path / 'prod-guard.db').as_posix()}"
    engine = create_engine(database_url)
    try:
        monkeypatch.setattr(settings, "APP_ENV", "production")
        with pytest.raises(RuntimeError, match="Refusing to run Base.metadata.create_all"):
            init_db_module.init_db(engine)
        assert inspect(engine).get_table_names() == []
    finally:
        engine.dispose()

    class FakePostgresDialect:
        name = "postgresql"

    class FakePostgresEngine:
        dialect = FakePostgresDialect()

    monkeypatch.setattr(settings, "APP_ENV", "development")
    with pytest.raises(RuntimeError, match="Refusing to run Base.metadata.create_all"):
        init_db_module.init_db(FakePostgresEngine())


def test_startup_strict_mode_rejects_empty_and_mismatched_schemas(tmp_path, monkeypatch):
    expected_head = init_db_module.get_expected_alembic_head()
    monkeypatch.setattr(settings, "APP_ENV", "production")

    # 1. Completely empty database -> fail clearly, never create tables.
    empty_url = f"sqlite:///{(tmp_path / 'empty-strict.db').as_posix()}"
    empty_engine = create_engine(empty_url)
    try:
        with pytest.raises(RuntimeError, match="not initialized"):
            init_db_module.initialize_database_on_startup(empty_engine)
        assert inspect(empty_engine).get_table_names() == []
    finally:
        empty_engine.dispose()

    # 2. Populated database without alembic_version -> fail clearly, never stamp.
    unversioned_url = f"sqlite:///{(tmp_path / 'unversioned-strict.db').as_posix()}"
    unversioned_engine = create_engine(unversioned_url)
    try:
        Base.metadata.create_all(bind=unversioned_engine)
        with pytest.raises(RuntimeError, match="missing alembic_version"):
            init_db_module.initialize_database_on_startup(unversioned_engine)
        assert "alembic_version" not in inspect(unversioned_engine).get_table_names()
    finally:
        unversioned_engine.dispose()

    # 3. Empty alembic_version table -> fail clearly (rolled-back/incomplete migration).
    empty_ver_url = f"sqlite:///{(tmp_path / 'empty-version-strict.db').as_posix()}"
    empty_ver_engine = create_engine(empty_ver_url)
    try:
        Base.metadata.create_all(bind=empty_ver_engine)
        with empty_ver_engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
        with pytest.raises(RuntimeError, match="empty alembic_version"):
            init_db_module.initialize_database_on_startup(empty_ver_engine)
    finally:
        empty_ver_engine.dispose()

    # 4. Wrong revision in alembic_version -> fail clearly.
    wrong_ver_url = f"sqlite:///{(tmp_path / 'wrong-version-strict.db').as_posix()}"
    wrong_ver_engine = create_engine(wrong_ver_url)
    try:
        Base.metadata.create_all(bind=wrong_ver_engine)
        with wrong_ver_engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('deadbeef0000')"))
        with pytest.raises(RuntimeError, match="revision mismatch"):
            init_db_module.initialize_database_on_startup(wrong_ver_engine)
    finally:
        wrong_ver_engine.dispose()

    # 5. Head revision present, but schema drifted (missing table) -> fail clearly.
    drift_url = f"sqlite:///{(tmp_path / 'drift-strict.db').as_posix()}"
    drift_engine = create_engine(drift_url)
    try:
        Base.metadata.create_all(bind=drift_engine)
        with drift_engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)"))
            conn.execute(
                text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
                {"rev": expected_head},
            )
            conn.execute(text("DROP TABLE investigation_alerts"))
        with pytest.raises(RuntimeError, match="investigation_alerts"):
            init_db_module.initialize_database_on_startup(drift_engine)
    finally:
        drift_engine.dispose()

    # 6. Properly migrated DB -> succeeds and returns head revision.
    migrated_url = f"sqlite:///{(tmp_path / 'migrated-strict.db').as_posix()}"
    mig = _run_alembic(migrated_url, "upgrade", "head")
    assert mig.returncode == 0
    migrated_engine = create_engine(migrated_url)
    try:
        assert init_db_module.initialize_database_on_startup(migrated_engine) == expected_head
    finally:
        migrated_engine.dispose()


def test_startup_local_sqlite_workflow_is_safe(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(settings, "APP_ENV", "development")

    # 1. Empty local SQLite -> initialized cleanly.
    empty_url = f"sqlite:///{(tmp_path / 'local-empty.db').as_posix()}"
    empty_engine = create_engine(empty_url)
    try:
        status = init_db_module.initialize_database_on_startup(empty_engine)
        assert status == "unversioned-local-sqlite"
        tables = set(inspect(empty_engine).get_table_names())
        assert EXPECTED_APP_TABLES.issubset(tables)
        assert "alembic_version" not in tables
    finally:
        empty_engine.dispose()

    # 2. Existing valid unversioned SQLite -> verified read-only, never stamped.
    with caplog.at_level("WARNING", logger="netsentinel.db"):
        existing_engine = create_engine(empty_url)
        try:
            status = init_db_module.initialize_database_on_startup(existing_engine)
            assert status == "unversioned-local-sqlite"
            assert "alembic_version" not in inspect(existing_engine).get_table_names()
        finally:
            existing_engine.dispose()
    assert any("no alembic_version table" in rec.message for rec in caplog.records)

    # 3. Existing local SQLite missing a column -> fails clearly without mutating.
    broken_url = f"sqlite:///{(tmp_path / 'local-broken.db').as_posix()}"
    broken_engine = create_engine(broken_url)
    try:
        with broken_engine.begin() as conn:
            for table_name, table in Base.metadata.tables.items():
                if table_name == "datasets":
                    conn.execute(text("CREATE TABLE datasets (id VARCHAR(36) PRIMARY KEY)"))
                else:
                    table.create(bind=conn)
        with pytest.raises(RuntimeError, match="Missing columns:.*datasets\\.filename"):
            init_db_module.initialize_database_on_startup(broken_engine)
    finally:
        broken_engine.dispose()


def test_render_blueprint_runs_alembic_before_uvicorn():
    render_yaml = (BACKEND_DIR.parent / "render.yaml").read_text(encoding="utf-8")
    assert "alembic upgrade head && uvicorn app.main:app" in render_yaml
    assert "healthCheckPath: /api/health" in render_yaml
    assert "value: production" in render_yaml
