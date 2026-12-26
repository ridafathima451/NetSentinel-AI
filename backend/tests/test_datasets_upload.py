import pytest

from app.core.config import settings


def _upload(client, content: bytes, filename: str = "traffic.csv"):
    return client.post(
        "/api/datasets/upload",
        files={"file": (filename, content, "text/csv")},
    )


def test_upload_accepts_well_formed_csv(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOAD_DIR", tmp_path)
    response = _upload(client, b"duration,bytes\n1,42\n2,10\n")
    assert response.status_code == 200
    assert response.json()["row_count"] == 2
    assert response.json()["column_count"] == 2


@pytest.mark.parametrize(
    ("content", "filename"),
    [
        (b"duration,bytes\n1,\"unfinished\n", "traffic.csv"),
        (b"duration,duration\n1,42\n", "traffic.csv"),
        (b"duration,bytes\n1,42,99\n", "traffic.csv"),
        (b"duration\n1\n", "traffic.csv"),
        (b"duration,bytes\n", "traffic.csv"),
        (b"duration,bytes\n1,2\n", "traffic.txt"),
    ],
)
def test_upload_rejects_malformed_empty_or_unsupported_csv(
    client, monkeypatch, tmp_path, content, filename
):
    monkeypatch.setattr(settings, "UPLOAD_DIR", tmp_path)
    response = _upload(client, content, filename)
    assert response.status_code == 400
    assert "Traceback" not in response.text
    assert str(tmp_path) not in response.text


def test_upload_enforces_configured_csv_row_limit(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(settings, "MAX_CSV_ROWS", 1)
    response = _upload(client, b"duration,bytes\n1,42\n2,10\n")
    assert response.status_code == 400
    assert "supported structure limits" in response.json()["detail"]


def test_upload_enforces_size_limit(client, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "UPLOAD_DIR", tmp_path)
    monkeypatch.setattr(settings, "MAX_UPLOAD_SIZE_MB", 0)
    response = _upload(client, b"duration,bytes\n1,42\n")
    assert response.status_code == 413
    assert "maximum allowed size" in response.json()["detail"]
