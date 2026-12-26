import uuid

from app.core.config import settings
from app.models.alert import Alert
from app.models.analysis import AnalysisJob
from app.models.dataset import Dataset
from app.models.investigation import Investigation


def _configure_local_storage(monkeypatch, root):
    root.mkdir()
    monkeypatch.setattr(settings, "DATA_DIR", root)
    monkeypatch.setattr(settings, "UPLOAD_DIR", root / "uploads")
    monkeypatch.setattr(settings, "SAMPLES_DIR", root / "samples")
    monkeypatch.setattr(settings, "MODELS_DIR", root / "models")
    monkeypatch.setattr(settings, "REPORTS_DIR", root / "reports")


def _add_dataset(db_session, dataset_id, file_path, *, row_count=1, has_ips=1):
    dataset = Dataset(
        id=dataset_id,
        filename="traffic.csv",
        original_filename="Traffic Dataset",
        file_path=str(file_path),
        file_size_bytes=128,
        row_count=row_count,
        column_count=3,
        has_ips=has_ips,
        columns_metadata=[],
    )
    db_session.add(dataset)
    db_session.flush()
    return dataset


def test_available_dataset_can_be_previewed_and_used_for_topology(
    client, db_session, monkeypatch, tmp_path
):
    storage_root = tmp_path / "storage"
    _configure_local_storage(monkeypatch, storage_root)
    csv_path = storage_root / "traffic.csv"
    csv_path.write_text(
        "Source IP,Destination IP,Bytes\n10.0.0.1,10.0.0.2,120\n",
        encoding="utf-8",
    )
    _add_dataset(db_session, "available-dataset", csv_path)
    db_session.commit()

    preview = client.get("/api/datasets/available-dataset/preview")
    topology = client.get("/api/topology/available-dataset")

    assert preview.status_code == 200
    assert preview.json()["preview_rows"][0]["Bytes"] == 120
    assert preview.json()["dataset"]["available"] is True
    assert topology.status_code == 200
    assert topology.json()["available"] is True
    assert len(topology.json()["nodes"]) == 2


def test_unavailable_preview_topology_and_analysis_return_safe_errors(
    client, db_session, monkeypatch, tmp_path
):
    storage_root = tmp_path / "storage"
    _configure_local_storage(monkeypatch, storage_root)
    storage_root.mkdir(exist_ok=True)
    outside_file = tmp_path / "outside.csv"
    outside_file.write_text(
        "Source IP,Destination IP,Bytes\n198.51.100.1,198.51.100.2,80\n",
        encoding="utf-8",
    )
    _add_dataset(
        db_session,
        "missing-dataset",
        storage_root / "missing.csv",
        has_ips=1,
    )
    _add_dataset(db_session, "outside-dataset", outside_file, has_ips=1)
    db_session.commit()

    missing_preview = client.get("/api/datasets/missing-dataset/preview")
    outside_preview = client.get("/api/datasets/outside-dataset/preview")
    missing_topology = client.get("/api/topology/missing-dataset")
    outside_topology = client.get("/api/topology/outside-dataset")
    missing_analysis = client.post(
        "/api/analysis/run",
        json={"dataset_id": "missing-dataset", "mode": "unsupervised"},
    )
    outside_analysis = client.post(
        "/api/analysis/run",
        json={"dataset_id": "outside-dataset", "mode": "unsupervised"},
    )

    assert missing_preview.status_code == 404
    assert missing_preview.json()["detail"] == (
        "Dataset file is missing from configured storage."
    )
    assert outside_preview.status_code == 403
    assert outside_preview.json()["detail"] == (
        "Dataset file is outside the configured storage root."
    )
    assert str(outside_file) not in outside_preview.text
    assert missing_topology.status_code == 404
    assert missing_topology.json()["detail"] == (
        "Dataset file is missing from configured storage."
    )
    assert outside_topology.status_code == 403
    assert str(outside_file) not in outside_topology.text
    assert missing_analysis.status_code == 404
    assert outside_analysis.status_code == 403
    assert db_session.query(AnalysisJob).count() == 0


def test_missing_historical_dataset_and_relationships_remain_unchanged(
    client, db_session, monkeypatch, tmp_path
):
    storage_root = tmp_path / "storage"
    _configure_local_storage(monkeypatch, storage_root)
    dataset = _add_dataset(
        db_session,
        "live-monitoring-stream",
        r"data\live_stream.pcap",
        row_count=400,
    )
    dataset.original_filename = "Live Network Stream"
    dataset.file_size_bytes = 4096
    job = AnalysisJob(
        id=str(uuid.uuid4()),
        dataset_id=dataset.id,
        pipeline_type="Simulated Live Stream",
        status="COMPLETED",
        total_records=400,
        anomalies_detected=20,
    )
    db_session.add(job)
    db_session.flush()
    alert = Alert(
        id=str(uuid.uuid4()),
        analysis_id=job.id,
        dataset_id=dataset.id,
        row_index=0,
        predicted_label="ANOMALY",
        anomaly_score=0.9,
        risk_level="HIGH",
    )
    investigation = Investigation(
        id=str(uuid.uuid4()),
        title="Historical stream investigation",
        summary="Existing historical association",
        priority="HIGH",
    )
    db_session.add_all([alert, investigation])
    db_session.flush()
    investigation.alerts.append(alert)
    db_session.commit()

    response = client.get("/api/datasets")
    stored_dataset = db_session.query(Dataset).filter_by(id=dataset.id).one()

    assert response.status_code == 200
    listed = next(item for item in response.json() if item["id"] == dataset.id)
    assert listed["available"] is False
    assert listed["row_count"] == 400
    assert listed["original_filename"] == "Live Network Stream"
    assert stored_dataset.file_path == r"data\live_stream.pcap"
    assert stored_dataset.row_count == 400
    assert stored_dataset.file_size_bytes == 4096
    assert db_session.query(AnalysisJob).filter_by(dataset_id=dataset.id).count() == 1
    assert db_session.query(Alert).filter_by(dataset_id=dataset.id).count() == 1
    stored_investigation = (
        db_session.query(Investigation).filter_by(id=investigation.id).one()
    )
    assert [stored_alert.id for stored_alert in stored_investigation.alerts] == [
        alert.id
    ]
