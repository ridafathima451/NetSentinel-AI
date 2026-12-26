from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import NullPool

from app.core.config import settings
from app.db.session import Base
import app.models

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata

_READ_ONLY_COMMANDS = {"current", "heads", "branches", "history", "show"}


def _should_guard_initial_schema() -> bool:
    cmd_opts = getattr(config, "cmd_opts", None)
    cmd = getattr(cmd_opts, "cmd", None)
    if cmd and hasattr(cmd[0], "__name__") and cmd[0].__name__ in _READ_ONLY_COMMANDS:
        return False
    return True


def ensure_initial_schema_is_empty(connection) -> None:
    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    if "alembic_version" not in existing_tables:
        if existing_tables or inspector.get_view_names():
            raise RuntimeError(
                "The initial migration only supports an empty database schema."
            )


def run_migrations_offline() -> None:
    context.configure(
        url=settings.DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}
    connectable = create_engine(
        settings.DATABASE_URL,
        poolclass=NullPool,
        connect_args=connect_args,
    )
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                if _should_guard_initial_schema():
                    ensure_initial_schema_is_empty(connection)
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
