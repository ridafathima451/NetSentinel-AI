import uuid

import httpx
import pytest

from app.core.config import settings
from app.models.analysis import AnalysisJob
from app.models.dataset import Dataset
from app.services.storage import FileStorage, StorageNotFoundError, StoragePathError


def _configure_report_storage(monkeypatch, tmp_path):
    data_root = tmp_path / "data"
    reports_root = data_root / "reports"
    reports_root.mkdir(parents=True)
    monkeypatch.setattr(settings, "DATA_DIR", data_root)
    monkeypatch.setattr(settings, "REPORTS_DIR", reports_root)
    return data_root, reports_root


def _add_dataset(db_session, dataset_id):
    db_session.add(
        Dataset(
            id=dataset_id,
            filename="traffic.csv",
            original_filename="Traffic Dataset",
            file_path=str(settings.DATA_DIR / "traffic.csv"),
            file_size_bytes=100,
            row_count=2,
            column_count=3,
        )
    )
    db_session.flush()


def _add_job(
    db_session,
    dataset_id,
    job_id,
    *,
    status="COMPLETED",
    results_csv_path=None,
):
    db_session.add(
        AnalysisJob(
            id=job_id,
            dataset_id=dataset_id,
            pipeline_type="Unsupervised (Isolation Forest)",
            status=status,
            total_records=2,
            anomalies_detected=1,
            results_csv_path=results_csv_path,
        )
    )


def test_history_reports_actual_export_and_html_report_availability(
    client, db_session, monkeypatch, tmp_path
):
    _, reports_root = _configure_report_storage(monkeypatch, tmp_path)
    dataset_id = str(uuid.uuid4())
    _add_dataset(db_session, dataset_id)

    valid_csv = reports_root / "valid.csv"
    valid_csv.write_text("duration,bytes\n1,42\n", encoding="utf-8")
    missing_csv = reports_root / "missing.csv"
    running_csv = reports_root / "running.csv"
    running_csv.write_text("duration,bytes\n2,10\n", encoding="utf-8")
    _add_job(db_session, dataset_id, "valid-export", results_csv_path=str(valid_csv))
    _add_job(db_session, dataset_id, "missing-export", results_csv_path=str(missing_csv))
    _add_job(db_session, dataset_id, "no-export")
    _add_job(
        db_session,
        dataset_id,
        "running-export",
        status="RUNNING",
        results_csv_path=str(running_csv),
    )
    db_session.commit()

    response = client.get("/api/reports/history")

    assert response.status_code == 200
    history = {item["id"]: item for item in response.json()}
    assert history["valid-export"]["html_report_available"] is True
    assert history["valid-export"]["csv_export_available"] is True
    assert history["valid-export"]["csv_export_reason"] is None
    assert history["missing-export"]["status"] == "COMPLETED"
    assert history["missing-export"]["html_report_available"] is True
    assert history["missing-export"]["csv_export_available"] is False
    assert history["missing-export"]["csv_export_reason"] == (
        "CSV export file is missing from configured storage."
    )
    assert history["no-export"]["csv_export_available"] is False
    assert history["no-export"]["csv_export_reason"] == (
        "No CSV export was recorded for this analysis."
    )
    assert history["running-export"]["html_report_available"] is False
    assert history["running-export"]["csv_export_available"] is False
    assert missing_csv.exists() is False

    csv_response = client.get("/api/analysis/valid-export/export-csv")
    html_response = client.get("/api/reports/analysis/valid-export/html")
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert csv_response.content == valid_csv.read_bytes()
    assert html_response.status_code == 200
    assert "Cybersecurity Investigation Report" in html_response.text


def test_completed_job_without_export_has_clear_download_error(
    client, db_session, monkeypatch, tmp_path
):
    _configure_report_storage(monkeypatch, tmp_path)
    dataset_id = str(uuid.uuid4())
    _add_dataset(db_session, dataset_id)
    _add_job(db_session, dataset_id, "completed-without-export")
    db_session.commit()

    response = client.get("/api/analysis/completed-without-export/export-csv")

    assert response.status_code == 404
    assert response.json()["detail"] == "No CSV export was recorded for this analysis."


def test_csv_export_rejects_out_of_root_and_traversal_paths(
    client, db_session, monkeypatch, tmp_path
):
    _, reports_root = _configure_report_storage(monkeypatch, tmp_path)
    dataset_id = str(uuid.uuid4())
    _add_dataset(db_session, dataset_id)

    outside_csv = tmp_path / "outside.csv"
    outside_csv.write_text("sensitive,data\nnot,export\n", encoding="utf-8")
    traversal_target = reports_root / "traversal.csv"
    traversal_target.write_text("duration,bytes\n3,11\n", encoding="utf-8")
    traversal_path = f"{reports_root}\\..\\reports\\traversal.csv"
    _add_job(db_session, dataset_id, "outside-export", results_csv_path=str(outside_csv))
    _add_job(db_session, dataset_id, "traversal-export", results_csv_path=traversal_path)
    db_session.commit()

    history_response = client.get("/api/reports/history")
    history = {item["id"]: item for item in history_response.json()}
    assert history["outside-export"]["csv_export_available"] is False
    assert history["traversal-export"]["csv_export_available"] is False

    for job_id in ("outside-export", "traversal-export"):
        response = client.get(f"/api/analysis/{job_id}/export-csv")
        assert response.status_code == 403
        assert "configured report storage" in response.json()["detail"]
        assert str(outside_csv) not in response.text
        assert str(traversal_target) not in response.text


def test_incomplete_analysis_cannot_download_export_or_report(
    client, db_session, monkeypatch, tmp_path
):
    _, reports_root = _configure_report_storage(monkeypatch, tmp_path)
    dataset_id = str(uuid.uuid4())
    _add_dataset(db_session, dataset_id)
    csv_path = reports_root / "running.csv"
    csv_path.write_text("duration,bytes\n2,10\n", encoding="utf-8")
    _add_job(
        db_session,
        dataset_id,
        "running-analysis",
        status="RUNNING",
        results_csv_path=str(csv_path),
    )
    db_session.commit()

    csv_response = client.get("/api/analysis/running-analysis/export-csv")
    html_response = client.get("/api/reports/analysis/running-analysis/html")

    assert csv_response.status_code == 409
    assert html_response.status_code == 409


def test_remote_export_availability_checks_object_and_storage_area(monkeypatch):
    remote_settings = settings.model_copy(
        update={
            "STORAGE_BACKEND": "supabase",
            "SUPABASE_URL": "https://storage.example.test",
            "SUPABASE_SERVICE_ROLE_KEY": "test-only-key",
            "SUPABASE_STORAGE_BUCKET": "private-fixtures",
        }
    )
    remote_storage = FileStorage(remote_settings)
    responses = [httpx.Response(200), httpx.Response(404)]
    checked_urls = []

    def mock_head(url, **kwargs):
        checked_urls.append(url)
        return responses.pop(0)

    monkeypatch.setattr("app.services.storage.httpx.head", mock_head)
    remote_storage.ensure_available(
        "supabase://private-fixtures/reports/export.csv",
        area="reports",
    )
    with pytest.raises(StoragePathError):
        remote_storage.ensure_available(
            "supabase://private-fixtures/uploads/export.csv",
            area="reports",
        )
    with pytest.raises(StoragePathError):
        remote_storage.ensure_available(
            "supabase://private-fixtures/reports/../uploads/export.csv",
            area="reports",
        )
    with pytest.raises(StorageNotFoundError):
        remote_storage.ensure_available(
            "supabase://private-fixtures/reports/missing.csv",
            area="reports",
        )
    assert checked_urls == [
        "https://storage.example.test/storage/v1/object/authenticated/"
        "private-fixtures/reports/export.csv",
        "https://storage.example.test/storage/v1/object/authenticated/"
        "private-fixtures/reports/missing.csv",
    ]
