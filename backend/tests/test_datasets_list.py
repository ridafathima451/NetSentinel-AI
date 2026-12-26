from app.models.dataset import Dataset
from app.core.config import settings


def test_list_datasets_reports_available_missing_and_outside_files_without_mutating(
    client, db_session, monkeypatch, tmp_path
):
    working_root = tmp_path / "storage-root"
    working_root.mkdir()
    existing_file = working_root / "available.csv"
    existing_file.write_text("Source IP,Destination IP\n10.0.0.1,10.0.0.2\n")
    missing_file = working_root / "missing.csv"
    outside_file = tmp_path / "outside.csv"
    outside_file.write_text("Source IP,Destination IP\n192.0.2.1,192.0.2.2\n")
    monkeypatch.setattr(settings, "DATA_DIR", working_root)

    available = Dataset(
        id="available-dataset",
        filename=existing_file.name,
        original_filename=existing_file.name,
        file_path=str(existing_file),
        file_size_bytes=existing_file.stat().st_size,
        row_count=1,
        column_count=2,
        has_ips=1,
    )
    unavailable = Dataset(
        id="unavailable-dataset",
        filename=missing_file.name,
        original_filename=missing_file.name,
        file_path=str(missing_file),
        file_size_bytes=0,
        row_count=1,
        column_count=2,
        has_ips=1,
    )
    outside = Dataset(
        id="outside-dataset",
        filename=outside_file.name,
        original_filename=outside_file.name,
        file_path=str(outside_file),
        file_size_bytes=outside_file.stat().st_size,
        row_count=1,
        column_count=2,
        has_ips=1,
    )
    db_session.add_all([available, unavailable, outside])
    db_session.commit()

    response = client.get("/api/datasets")

    assert response.status_code == 200
    listed = {dataset["id"]: dataset for dataset in response.json()}
    assert set(listed) == {"available-dataset", "unavailable-dataset", "outside-dataset"}
    assert listed["available-dataset"]["available"] is True
    assert listed["available-dataset"]["availability_reason"] is None
    assert listed["unavailable-dataset"]["available"] is False
    assert listed["unavailable-dataset"]["availability_reason"] == (
        "Dataset file is missing from configured storage."
    )
    assert listed["outside-dataset"]["available"] is False
    assert listed["outside-dataset"]["availability_reason"] == (
        "Dataset file is outside the configured storage root."
    )
    assert db_session.query(Dataset).count() == 3
