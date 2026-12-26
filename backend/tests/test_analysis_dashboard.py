import uuid

from app.models.analysis import AnalysisJob
from app.models.dataset import Dataset


def _create_dataset(db_session):
    dataset_id = str(uuid.uuid4())
    db_session.add(
        Dataset(
            id=dataset_id,
            filename="dashboard.csv",
            original_filename="dashboard.csv",
            file_path="dashboard.csv",
            file_size_bytes=0,
            row_count=0,
            column_count=0,
        )
    )
    db_session.flush()
    return dataset_id


def _add_job(db_session, dataset_id, *, status, records, anomalies):
    db_session.add(
        AnalysisJob(
            id=str(uuid.uuid4()),
            dataset_id=dataset_id,
            pipeline_type="Unsupervised (Isolation Forest)",
            status=status,
            total_records=records,
            anomalies_detected=anomalies,
        )
    )


def _get_dashboard_stats(client):
    response = client.get("/api/analysis/dashboard")
    assert response.status_code == 200
    return response.json()


def test_dashboard_totals_include_one_completed_job(client, db_session):
    dataset_id = _create_dataset(db_session)
    _add_job(
        db_session,
        dataset_id,
        status="COMPLETED",
        records=100,
        anomalies=12,
    )
    db_session.commit()

    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 100
    assert stats["total_anomalies_detected"] == 12
    assert stats["completed_records_analyzed"] == 100
    assert stats["completed_anomalies_detected"] == 12
    assert stats["running_analysis_jobs"] == 0


def test_dashboard_totals_sum_multiple_completed_jobs(client, db_session):
    dataset_id = _create_dataset(db_session)
    _add_job(db_session, dataset_id, status="COMPLETED", records=100, anomalies=12)
    _add_job(db_session, dataset_id, status="COMPLETED", records=250, anomalies=8)
    db_session.commit()

    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 350
    assert stats["total_anomalies_detected"] == 20
    assert stats["completed_records_analyzed"] == 350
    assert stats["completed_anomalies_detected"] == 20
    assert stats["running_analysis_jobs"] == 0


def test_dashboard_separates_completed_and_active_jobs(client, db_session):
    dataset_id = _create_dataset(db_session)
    _add_job(db_session, dataset_id, status="COMPLETED", records=100, anomalies=12)
    _add_job(db_session, dataset_id, status="RUNNING", records=400, anomalies=30)
    _add_job(db_session, dataset_id, status="PROCESSING", records=300, anomalies=20)
    db_session.commit()

    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 100
    assert stats["total_anomalies_detected"] == 12
    assert stats["completed_records_analyzed"] == 100
    assert stats["completed_anomalies_detected"] == 12
    assert stats["running_analysis_jobs"] == 2


def test_dashboard_excludes_failed_jobs_from_completed_totals(client, db_session):
    dataset_id = _create_dataset(db_session)
    _add_job(db_session, dataset_id, status="COMPLETED", records=100, anomalies=12)
    _add_job(db_session, dataset_id, status="FAILED", records=400, anomalies=30)
    db_session.commit()

    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 100
    assert stats["total_anomalies_detected"] == 12
    assert stats["completed_records_analyzed"] == 100
    assert stats["completed_anomalies_detected"] == 12
    assert stats["running_analysis_jobs"] == 0


def test_dashboard_with_only_running_jobs_has_zero_completed_totals(
    client, db_session
):
    dataset_id = _create_dataset(db_session)
    _add_job(db_session, dataset_id, status="RUNNING", records=400, anomalies=30)
    db_session.commit()

    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 0
    assert stats["total_anomalies_detected"] == 0
    assert stats["completed_records_analyzed"] == 0
    assert stats["completed_anomalies_detected"] == 0
    assert stats["running_analysis_jobs"] == 1


def test_dashboard_with_no_analysis_jobs_has_zero_metrics(client):
    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 0
    assert stats["total_anomalies_detected"] == 0
    assert stats["completed_records_analyzed"] == 0
    assert stats["completed_anomalies_detected"] == 0
    assert stats["running_analysis_jobs"] == 0


def test_dashboard_counts_completed_job_with_zero_anomalies(client, db_session):
    dataset_id = _create_dataset(db_session)
    _add_job(db_session, dataset_id, status="COMPLETED", records=100, anomalies=0)
    db_session.commit()

    stats = _get_dashboard_stats(client)

    assert stats["total_records_analyzed"] == 100
    assert stats["total_anomalies_detected"] == 0
    assert stats["completed_records_analyzed"] == 100
    assert stats["completed_anomalies_detected"] == 0
    assert stats["running_analysis_jobs"] == 0
