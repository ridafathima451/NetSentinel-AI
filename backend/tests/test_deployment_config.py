import uuid
from pathlib import Path

import pandas as pd
import pytest
from pydantic import ValidationError

from app.core.config import LOCAL_WORKING_ROOT, PROJECT_ROOT, Settings, settings
from app.models.dataset import Dataset
from app.models.model_record import TrainedModel
from app.services.storage import FileStorage, StorageError


def test_postgresql_urls_use_psycopg_driver():
    settings = Settings(
        _env_file=None,
        DATABASE_URL="postgres://analyst:example-password@db.example.test:5432/netsentinel",
    )
    assert settings.DATABASE_URL == (
        "postgresql+psycopg://analyst:example-password@db.example.test:5432/netsentinel"
    )


def test_production_settings_reject_default_sqlite_and_accept_postgresql():
    with pytest.raises(ValidationError, match="Production requires a PostgreSQL"):
        Settings(_env_file=None, APP_ENV="production")

    production = Settings(
        _env_file=None,
        APP_ENV="production",
        DATABASE_URL="postgresql://test-user:test-password@db.example.test:5432/netsentinel",
    )
    assert production.DATABASE_URL.startswith("postgresql+psycopg://")


def test_sqlite_settings_reject_protected_project_backup_and_recovery_paths():
    protected_paths = [
        PROJECT_ROOT / "data" / "netsentinel.db",
        PROJECT_ROOT / "data" / "netsentinel.db.damaged-preserved-copy",
        Path.home()
        / "NetSentinel-AI-local-data-backup-20261109-0011"
        / "data"
        / "netsentinel.db",
        Path.home()
        / "AppData"
        / "Local"
        / "NetSentinel-Recovery"
        / "recovery"
        / "netsentinel-recovered.sqlite",
    ]
    for protected_path in protected_paths:
        with pytest.raises(ValidationError, match="preserved backup"):
            Settings(_env_file=None, DATABASE_URL=f"sqlite:///{protected_path}")

    working = Settings(
        _env_file=None,
        DATABASE_URL=f"sqlite:///{LOCAL_WORKING_ROOT / 'netsentinel.db'}",
    )
    assert Path(working.DATABASE_URL.removeprefix("sqlite:///")).resolve() == (
        LOCAL_WORKING_ROOT / "netsentinel.db"
    ).resolve()


def test_invalid_database_url_errors_do_not_display_connection_values():
    with pytest.raises(ValidationError) as error:
        Settings(
            _env_file=None,
            DATABASE_URL="not-a-valid-connection-url",
        )
    assert "not-a-valid-connection-url" not in str(error.value)


def test_cors_origins_are_explicit_and_include_frontend_origin():
    settings = Settings(
        _env_file=None,
        CORS_ORIGINS=["https://netsentinel.example"],
        FRONTEND_ORIGIN="https://netsentinel-preview.example/",
    )
    assert settings.allowed_origins == [
        "https://netsentinel.example",
        "https://netsentinel-preview.example",
    ]

    with pytest.raises(ValidationError):
        Settings(_env_file=None, CORS_ORIGINS=["*"])


def test_default_supabase_bucket_matches_project_deployment_target():
    settings = Settings(_env_file=None)
    assert settings.SUPABASE_STORAGE_BUCKET == "netsentinel-storage"


def test_local_storage_round_trip_and_missing_remote_credentials(tmp_path):
    settings = Settings(
        _env_file=None,
        STORAGE_BACKEND="local",
        DATA_DIR=tmp_path,
        UPLOAD_DIR=tmp_path / "uploads",
        MODELS_DIR=tmp_path / "models",
        REPORTS_DIR=tmp_path / "reports",
        SAMPLES_DIR=tmp_path / "samples",
    )
    local_storage = FileStorage(settings)
    location = local_storage.persist_bytes(b"safe test fixture", "reports/result.csv")
    assert local_storage.read_bytes(location) == b"safe test fixture"
    local_storage.delete(location)

    remote_settings = Settings(_env_file=None, STORAGE_BACKEND="supabase")
    with pytest.raises(StorageError, match="SUPABASE_URL"):
        FileStorage(remote_settings).validate_configuration()


def test_supabase_authorization_header_contains_bearer_scheme_without_logging_key():
    test_key = "private-test-value-not-a-credential"
    authorization = FileStorage()._headers(test_key)["Authorization"]
    assert authorization == "Bearer " + test_key
    assert authorization != "******"


def test_supabase_file_upload_uses_bearer_authorization(monkeypatch, tmp_path):
    settings = Settings(
        _env_file=None,
        STORAGE_BACKEND="supabase",
        SUPABASE_URL="https://storage.example.test",
        SUPABASE_SERVICE_ROLE_KEY="file-upload-test-value",
        SUPABASE_STORAGE_BUCKET="private-fixtures",
    )
    storage = FileStorage(settings)
    source = tmp_path / "upload.csv"
    source.write_bytes(b"duration,bytes\n1,42\n")
    calls = {}

    class FakeResponse:
        status_code = 201

    def fake_post(url, **kwargs):
        calls["post"] = (url, kwargs)
        return FakeResponse()

    monkeypatch.setattr("app.services.storage.httpx.post", fake_post)
    location = storage.persist_file(source, "uploads/upload.csv")
    assert location == "supabase://private-fixtures/uploads/upload.csv"
    assert calls["post"][1]["headers"]["Authorization"] == (
        "Bearer " + settings.SUPABASE_SERVICE_ROLE_KEY
    )


def test_supabase_storage_uses_private_server_side_requests(monkeypatch):
    settings = Settings(
        _env_file=None,
        STORAGE_BACKEND="supabase",
        SUPABASE_URL="https://storage.example.test",
        SUPABASE_SERVICE_ROLE_KEY="example-only-not-a-real-key",
        SUPABASE_STORAGE_BUCKET="private-fixtures",
    )
    storage = FileStorage(settings)
    calls = {}

    class FakeResponse:
        status_code = 201
        content = b"private object"

    def fake_post(url, **kwargs):
        calls["post"] = (url, kwargs)
        return FakeResponse()

    def fake_get(url, **kwargs):
        calls["get"] = (url, kwargs)
        return FakeResponse()

    def fake_delete(url, **kwargs):
        calls["delete"] = (url, kwargs)
        return FakeResponse()

    monkeypatch.setattr("app.services.storage.httpx.post", fake_post)
    monkeypatch.setattr("app.services.storage.httpx.get", fake_get)
    monkeypatch.setattr("app.services.storage.httpx.delete", fake_delete)

    location = storage.persist_bytes(b"fixture", "models/model.joblib")
    assert location == "supabase://private-fixtures/models/model.joblib"
    assert calls["post"][1]["headers"]["Authorization"] == (
        "Bearer example-only-not-a-real-key"
    )
    assert storage.read_bytes(location) == b"private object"
    assert "/authenticated/private-fixtures/models/model.joblib" in calls["get"][0]
    assert calls["get"][1]["headers"]["Authorization"] == (
        "Bearer " + settings.SUPABASE_SERVICE_ROLE_KEY
    )
    storage.delete(location)
    assert calls["delete"][1]["json"] == {"prefixes": ["models/model.joblib"]}
    assert calls["delete"][1]["headers"]["Authorization"] == (
        "Bearer " + settings.SUPABASE_SERVICE_ROLE_KEY
    )


def test_analysis_reports_missing_model_artifact(
    client, db_session, monkeypatch, tmp_path
):
    data_root = tmp_path / "data"
    models_root = tmp_path / "models"
    data_root.mkdir()
    models_root.mkdir()
    monkeypatch.setattr(settings, "DATA_DIR", data_root)
    monkeypatch.setattr(settings, "MODELS_DIR", models_root)
    dataset_id = str(uuid.uuid4())
    model_id = str(uuid.uuid4())
    csv_path = data_root / "flows.csv"
    pd.DataFrame({
        "Feature One": list(range(20)),
        "Feature Two": [value * 3 for value in range(20)],
        "Label": ["BENIGN"] * 10 + ["PortScan"] * 10,
    }).to_csv(csv_path, index=False)
    db_session.add(Dataset(
        id=dataset_id,
        filename="flows.csv",
        original_filename="flows.csv",
        file_path=str(csv_path),
        file_size_bytes=csv_path.stat().st_size,
        row_count=20,
        column_count=3,
        columns_metadata=[],
    ))
    db_session.add(TrainedModel(
        id=model_id,
        name="Missing artifact test",
        algorithm="random_forest",
        task_type="classification",
        features_used=["Feature One", "Feature Two"],
        artifact_path=str(models_root / "missing.joblib"),
    ))
    db_session.commit()

    response = client.post("/api/analysis/run", json={
        "dataset_id": dataset_id,
        "model_id": model_id,
        "mode": "hybrid",
        "contamination": 0.1,
    })
    assert response.status_code == 503
    assert "artifact is missing or unreadable" in response.json()["detail"]
