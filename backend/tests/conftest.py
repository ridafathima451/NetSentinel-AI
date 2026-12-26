import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import URL, make_url
from sqlalchemy.orm import sessionmaker

PROJECT_ROOT = Path(__file__).resolve().parents[2]
BACKUP_ROOT = Path.home() / "NetSentinel-AI-local-data-backup-20261109-0011"
PROJECT_DATABASE = PROJECT_ROOT / "data" / "netsentinel.db"


def _protected_database_paths() -> set[Path]:
    protected = {PROJECT_DATABASE, BACKUP_ROOT / "data" / "netsentinel.db"}
    protected.update(
        (PROJECT_ROOT / "data").glob("netsentinel.db.damaged-preserved-*")
    )
    if BACKUP_ROOT.exists():
        protected.update(
            path
            for path in BACKUP_ROOT.rglob("*")
            if path.is_file()
            and path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}
        )
    return {path.resolve() for path in protected}


def assert_database_url_is_safe(database_url: str | URL) -> None:
    url = make_url(str(database_url))
    if not url.drivername.startswith("sqlite") or not url.database:
        return
    database_path = url.database
    if database_path == ":memory:":
        return
    if database_path.startswith("file:"):
        database_path = unquote(database_path[5:].split("?", 1)[0])
    resolved_database = Path(database_path).resolve()
    for protected_database in _protected_database_paths():
        if resolved_database == protected_database or (
            resolved_database.exists()
            and protected_database.exists()
            and os.path.samefile(resolved_database, protected_database)
        ):
            raise RuntimeError(
                "Refusing to run tests against the project or a preserved SQLite database."
            )


configured_database_url = os.environ.get("DATABASE_URL")
if configured_database_url:
    assert_database_url_is_safe(configured_database_url)

_test_directory = tempfile.TemporaryDirectory(prefix="netsentinel-pytest-")
TEST_ROOT = Path(_test_directory.name).resolve()
TEST_DATABASE_PATH = TEST_ROOT / "netsentinel-test.sqlite3"
TEST_DATABASE_URL = str(
    make_url(f"sqlite:///{TEST_DATABASE_PATH.as_posix()}")
)
assert_database_url_is_safe(TEST_DATABASE_URL)

# Redirect application settings and file outputs before importing the app.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL
for directory_name in (
    "DATA_DIR",
    "UPLOAD_DIR",
    "MODELS_DIR",
    "REPORTS_DIR",
    "SAMPLES_DIR",
):
    os.environ[directory_name] = str(TEST_ROOT / directory_name.lower())

os.environ["DEBUG"] = "False"
os.environ["APP_ENV"] = "development"
os.environ["STORAGE_BACKEND"] = "local"
os.environ["GEMINI_API_KEY"] = ""
os.environ["ALLOW_LIVE_CAPTURE"] = "False"
os.environ["SUPABASE_URL"] = "https://auth.example.test"
os.environ["SUPABASE_JWT_SECRET"] = "test-only-signing-secret-not-a-real-credential"
os.environ["SUPABASE_AUTHORIZED_USER_ID"] = "test-authorized-user"

# Keep app imports consistent so dependency overrides use the routed get_db.
backend_path = str(Path(__file__).resolve().parents[1])
if backend_path not in sys.path:
    sys.path.insert(0, backend_path)

from app.core.config import settings
from app.core.auth import require_authenticated_user
from app.db.session import Base, engine, get_db
from app import main as app_module

app = app_module.app

assert_database_url_is_safe(settings.DATABASE_URL)
assert_database_url_is_safe(engine.url)
if not engine.url.database or Path(engine.url.database).resolve() != TEST_DATABASE_PATH:
    raise RuntimeError("The application test engine is not using the isolated test database.")

TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


@pytest.fixture(scope="session", autouse=True)
def setup_test_db():
    assert_database_url_is_safe(engine.url)
    try:
        Base.metadata.create_all(bind=engine)
        yield
    finally:
        assert_database_url_is_safe(engine.url)
        if not engine.url.database or Path(engine.url.database).resolve() != TEST_DATABASE_PATH:
            raise RuntimeError("Refusing to tear down a database outside the test directory.")
        try:
            Base.metadata.drop_all(bind=engine)
        finally:
            engine.dispose()
            _test_directory.cleanup()


@pytest.fixture
def db_session():
    connection = engine.connect()
    transaction = connection.begin()
    session = TestingSessionLocal(bind=connection)
    yield session
    try:
        session.close()
    except Exception:
        pass
    try:
        if transaction.is_active:
            transaction.rollback()
    except Exception:
        pass
    try:
        connection.close()
    except Exception:
        pass


@pytest.fixture
def client(db_session, monkeypatch):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[require_authenticated_user] = lambda: {
        "sub": "test-authorized-user",
        "role": "authenticated",
    }
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def unauthenticated_client(db_session, monkeypatch):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def auth_token():
    import time
    import jwt

    from app.core.config import settings

    return jwt.encode(
        {
            "iss": f"{settings.SUPABASE_URL}/auth/v1",
            "aud": settings.SUPABASE_JWT_AUDIENCE,
            "sub": settings.SUPABASE_AUTHORIZED_USER_ID,
            "role": "authenticated",
            "iat": int(time.time()),
            "exp": int(time.time()) + 3600,
        },
        settings.SUPABASE_JWT_SECRET,
        algorithm="HS256",
    )
