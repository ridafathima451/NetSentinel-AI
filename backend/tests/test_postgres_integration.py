"""Opt-in integration verification against a disposable empty PostgreSQL database.

This module is skipped during normal test runs so pytest never touches a real
database. To run it against an isolated, empty staging or CI PostgreSQL instance:

    NETSENTINEL_TEST_POSTGRES_DISPOSABLE=1
    NETSENTINEL_TEST_POSTGRES_URL=postgresql+psycopg://<user>:<pass>@<host>:<port>/<empty_db>
    python -m pytest backend/tests/test_postgres_integration.py -v

Safety guarantees:
- Requires both NETSENTINEL_TEST_POSTGRES_URL and NETSENTINEL_TEST_POSTGRES_DISPOSABLE=1.
- Refuses to proceed if the target database already contains any tables or views.
- Never runs DROP DATABASE, DROP TABLE, TRUNCATE, or alembic downgrade.
- Rolls back its ORM smoke-test transaction so no fixture rows persist.
"""

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import uuid

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, settings
from app.db import init_db as init_db_module
from app.db.session import Base
from app.models.alert import Alert
from app.models.analysis import AnalysisJob
from app.models.dataset import Dataset
from app.models.investigation import Investigation, InvestigationNote
from app.models.model_record import TrainedModel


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


def _normalize_disposable_postgres_url(
    url: str | None,
    disposable_flag: str | None,
) -> str:
    if not url or not url.strip():
        raise ValueError("NETSENTINEL_TEST_POSTGRES_URL is not configured.")
    if disposable_flag != "1":
        raise ValueError(
            "Refusing to run PostgreSQL integration test without "
            "NETSENTINEL_TEST_POSTGRES_DISPOSABLE=1."
        )
    normalized = Settings(
        _env_file=None,
        APP_ENV="production",
        DATABASE_URL=url.strip(),
    ).DATABASE_URL
    if not normalized.startswith("postgresql+psycopg://"):
        raise ValueError("Test URL must be a PostgreSQL connection URL.")
    return normalized


def _run_alembic(database_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["APP_ENV"] = "production"
    env["DATABASE_URL"] = database_url
    return subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(ALEMBIC_INI), *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_postgres_opt_in_guard_rejects_missing_flag_or_non_postgres():
    with pytest.raises(ValueError, match="not configured"):
        _normalize_disposable_postgres_url(None, "1")
    with pytest.raises(ValueError, match="DISPOSABLE=1"):
        _normalize_disposable_postgres_url(
            "postgresql://u:p@localhost:5432/empty_db",
            None,
        )
    with pytest.raises(ValueError, match="PostgreSQL"):
        _normalize_disposable_postgres_url("sqlite:///:memory:", "1")
    assert _normalize_disposable_postgres_url(
        "postgres://u:p@localhost:5432/empty_db",
        "1",
    ) == "postgresql+psycopg://u:p@localhost:5432/empty_db"


def test_disposable_postgresql_full_migration_and_startup_lifecycle(monkeypatch):
    raw_url = os.environ.get("NETSENTINEL_TEST_POSTGRES_URL")
    disposable_flag = os.environ.get("NETSENTINEL_TEST_POSTGRES_DISPOSABLE")
    if not raw_url or disposable_flag != "1":
        pytest.skip(
            "Set NETSENTINEL_TEST_POSTGRES_URL and "
            "NETSENTINEL_TEST_POSTGRES_DISPOSABLE=1 to run against a disposable "
            "empty PostgreSQL database."
        )

    database_url = _normalize_disposable_postgres_url(raw_url, disposable_flag)
    expected_head = init_db_module.get_expected_alembic_head()
    pg_engine = create_engine(database_url, pool_pre_ping=True)

    try:
        # 1. Safety gate: target schema must be completely empty before migrating.
        with pg_engine.connect() as conn:
            inspector = inspect(conn)
            existing_tables = inspector.get_table_names()
            existing_views = inspector.get_view_names()
            if existing_tables or existing_views:
                pytest.fail(
                    "Refusing to migrate non-empty PostgreSQL database. "
                    f"Found tables={existing_tables}, views={existing_views}."
                )

        # 2. Startup and init_db must refuse an empty PostgreSQL database.
        monkeypatch.setattr(settings, "APP_ENV", "production")
        with pytest.raises(RuntimeError, match="Refusing to run Base.metadata.create_all"):
            init_db_module.init_db(pg_engine)
        with pytest.raises(RuntimeError, match="not initialized"):
            init_db_module.initialize_database_on_startup(pg_engine)

        # 3. Initial Alembic migration must commit all tables and alembic_version.
        first_upgrade = _run_alembic(database_url, "upgrade", "head")
        assert first_upgrade.returncode == 0, f"Alembic upgrade failed: {first_upgrade.stderr}"

        with pg_engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert (EXPECTED_APP_TABLES | {"alembic_version"}).issubset(tables)
            revisions = [
                row[0]
                for row in conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
            ]
            assert revisions == [expected_head]

            mc = MigrationContext.configure(conn, opts={"compare_type": True})
            diffs = compare_metadata(mc, Base.metadata)
            assert diffs == [], f"Schema drift detected on PostgreSQL: {diffs}"

        # 4. Repeated alembic upgrade head must be idempotent, and current reports head.
        second_upgrade = _run_alembic(database_url, "upgrade", "head")
        assert second_upgrade.returncode == 0, f"Second upgrade failed: {second_upgrade.stderr}"
        current = _run_alembic(database_url, "current")
        assert current.returncode == 0, f"alembic current failed: {current.stderr}"
        assert expected_head in current.stdout

        # 5. Production startup check succeeds read-only against migrated PostgreSQL.
        assert init_db_module.initialize_database_on_startup(pg_engine) == expected_head

        # 6. Smoke-test ORM writes (JSON, aware UTC DateTime, FKs, M2M) and roll back.
        now = datetime.now(timezone.utc)
        connection = pg_engine.connect()
        transaction = connection.begin()
        Session = sessionmaker(bind=connection, autocommit=False, autoflush=False)
        session = Session()
        try:
            dataset_id = str(uuid.uuid4())
            analysis_id = str(uuid.uuid4())
            alert_id = str(uuid.uuid4())
            investigation_id = str(uuid.uuid4())
            note_id = str(uuid.uuid4())
            model_id = str(uuid.uuid4())

            dataset = Dataset(
                id=dataset_id,
                filename="pg-smoke.csv",
                original_filename="pg-smoke.csv",
                file_path="/tmp/pg-smoke.csv",
                file_size_bytes=128,
                row_count=10,
                column_count=2,
                columns_metadata=[{"name": "duration", "dtype": "float64"}],
                created_at=now,
            )
            model = TrainedModel(
                id=model_id,
                name="pg-smoke-model",
                algorithm="random_forest",
                task_type="classification",
                features_used=["duration"],
                artifact_path="/tmp/pg-smoke.joblib",
                created_at=now,
            )
            analysis = AnalysisJob(
                id=analysis_id,
                dataset_id=dataset_id,
                model_id=model_id,
                pipeline_type="supervised_rf",
                status="COMPLETED",
                summary_metrics={"accuracy": 0.99},
                created_at=now,
            )
            alert = Alert(
                id=alert_id,
                analysis_id=analysis_id,
                dataset_id=dataset_id,
                row_index=0,
                predicted_label="PortScan",
                anomaly_score=0.92,
                features_payload={"duration": 1.25},
                top_explanations=[{"feature": "duration", "impact": 0.8}],
                created_at=now,
            )
            investigation = Investigation(
                id=investigation_id,
                title="PG Smoke Investigation",
                alerts=[alert],
                created_at=now,
                updated_at=now,
            )
            note = InvestigationNote(
                id=note_id,
                investigation_id=investigation_id,
                content="Smoke test note.",
                created_at=now,
            )
            session.add_all([dataset, model, analysis, alert, investigation, note])
            session.flush()

            fetched = session.get(Investigation, investigation_id)
            assert fetched is not None
            assert len(fetched.alerts) == 1
            assert fetched.alerts[0].features_payload == {"duration": 1.25}
        finally:
            session.close()
            transaction.rollback()
            connection.close()

        # Verify rollback left no smoke-test rows behind.
        with pg_engine.connect() as conn:
            for table_name in EXPECTED_APP_TABLES:
                count = conn.execute(text(f"SELECT COUNT(*) FROM {table_name}")).scalar_one()
                assert count == 0, f"Expected 0 rows in {table_name} after rollback, found {count}"
    finally:
        pg_engine.dispose()
