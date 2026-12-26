import logging
from pathlib import Path
from typing import Optional

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from app.core.config import settings
from app.db.session import Base, engine
import app.models  # ensure models are registered with Base.metadata

logger = logging.getLogger("netsentinel.db")

BACKEND_DIR = Path(__file__).resolve().parents[2]
ALEMBIC_INI_PATH = BACKEND_DIR / "alembic.ini"
ALEMBIC_SCRIPT_LOCATION = BACKEND_DIR / "alembic"


def _is_sqlite(target_engine: Engine) -> bool:
    return target_engine.dialect.name == "sqlite"


def _is_hosted_or_non_sqlite(target_engine: Engine) -> bool:
    return settings.APP_ENV == "production" or not _is_sqlite(target_engine)


def get_expected_alembic_head() -> str:
    """Return the single expected Alembic head revision from the local migration scripts."""
    alembic_cfg = Config(str(ALEMBIC_INI_PATH))
    alembic_cfg.set_main_option("script_location", str(ALEMBIC_SCRIPT_LOCATION))
    script = ScriptDirectory.from_config(alembic_cfg)
    heads = script.get_heads()
    if len(heads) != 1:
        raise RuntimeError(
            f"Expected exactly one Alembic head revision, found {len(heads)}: {heads}."
        )
    return heads[0]


def _check_tables_and_columns(inspector, existing_tables: set[str]) -> None:
    expected_tables = Base.metadata.tables
    missing_tables = sorted(set(expected_tables.keys()) - existing_tables)
    if missing_tables:
        raise RuntimeError(
            "Database schema is incompatible with application models. "
            f"Missing tables: {', '.join(missing_tables)}."
        )

    missing_columns: list[str] = []
    for table_name, table in sorted(expected_tables.items()):
        actual_columns = {col["name"] for col in inspector.get_columns(table_name)}
        for column in table.columns:
            if column.name not in actual_columns:
                missing_columns.append(f"{table_name}.{column.name}")

    if missing_columns:
        raise RuntimeError(
            "Database schema is incompatible with application models. "
            f"Missing columns: {', '.join(missing_columns)}."
        )


def verify_schema_compatibility(
    target_engine: Optional[Engine] = None,
    *,
    require_alembic_head: Optional[bool] = None,
) -> str:
    """Read-only check verifying the target database matches the expected schema.

    Never creates, alters, stamps, resets, or drops database objects.
    Returns the verified Alembic revision ID, or 'unversioned-local-sqlite' when
    an unversioned local development SQLite database matches all expected tables
    and columns.
    """
    active_engine = target_engine or engine
    strict_alembic = (
        _is_hosted_or_non_sqlite(active_engine)
        if require_alembic_head is None
        else require_alembic_head
    )
    expected_head = get_expected_alembic_head()

    with active_engine.connect() as conn:
        inspector = inspect(conn)
        existing_tables = set(inspector.get_table_names())
        existing_views = set(inspector.get_view_names())
        has_version_table = "alembic_version" in existing_tables

        if not has_version_table:
            if strict_alembic:
                if not existing_tables and not existing_views:
                    raise RuntimeError(
                        "Database schema is not initialized (no tables found). "
                        "Run 'alembic upgrade head' before starting the server. "
                        "Automatic create_all() is disabled for hosted and non-SQLite databases."
                    )
                raise RuntimeError(
                    "Database schema is not managed by Alembic (missing alembic_version table). "
                    "Do not run automatic create_all() or silently stamp an existing database; "
                    "reconcile migration history manually before starting the server."
                )

            _check_tables_and_columns(inspector, existing_tables)
            logger.warning(
                "Local SQLite database has no alembic_version table; all expected "
                "tables and columns are present. Proceeding without modifying or "
                "stamping the database."
            )
            return "unversioned-local-sqlite"

        revisions = [
            row[0]
            for row in conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        ]
        if not revisions:
            raise RuntimeError(
                "Database contains an empty alembic_version table, indicating an "
                "incomplete or rolled-back migration. Do not silently stamp it; "
                "inspect and reconcile the database before starting the server."
            )
        if revisions != [expected_head]:
            raise RuntimeError(
                f"Database schema revision mismatch: found {revisions}, "
                f"expected head ['{expected_head}']. "
                "Run 'alembic upgrade head' or reconcile migration history before starting the server."
            )

        _check_tables_and_columns(inspector, existing_tables)
        return expected_head


def init_db(target_engine: Optional[Engine] = None) -> None:
    """Create missing tables using SQLAlchemy metadata (local development SQLite only)."""
    active_engine = target_engine or engine
    if _is_hosted_or_non_sqlite(active_engine):
        raise RuntimeError(
            "Refusing to run Base.metadata.create_all() against a production or "
            "non-SQLite database. Use 'alembic upgrade head' as the authoritative "
            "schema migration mechanism."
        )
    logger.info("Initializing empty local SQLite database tables...")
    Base.metadata.create_all(bind=active_engine)
    logger.info("Local SQLite database tables initialized successfully.")


def initialize_database_on_startup(target_engine: Optional[Engine] = None) -> str:
    """Enforce safe database startup behavior across environments.

    - Production or non-SQLite databases (e.g. hosted PostgreSQL): NEVER call
      create_all(); strictly verify Alembic revision == head and schema
      compatibility.
    - Local development SQLite: initialize tables only if the database is
      completely empty (no tables and no views). For any existing SQLite
      database, perform read-only schema compatibility verification without
      calling create_all() or silently stamping alembic_version.
    """
    active_engine = target_engine or engine
    if _is_hosted_or_non_sqlite(active_engine):
        verified = verify_schema_compatibility(active_engine, require_alembic_head=True)
        logger.info("Verified database schema at Alembic revision %s.", verified)
        return verified

    with active_engine.connect() as conn:
        inspector = inspect(conn)
        is_empty = (
            not inspector.get_table_names()
            and not inspector.get_view_names()
        )

    if is_empty:
        init_db(active_engine)
        verified = verify_schema_compatibility(active_engine, require_alembic_head=False)
        return verified

    verified = verify_schema_compatibility(active_engine, require_alembic_head=False)
    logger.info("Verified local SQLite database schema (%s).", verified)
    return verified


if __name__ == "__main__":
    init_db()

