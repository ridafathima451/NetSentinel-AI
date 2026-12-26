from io import BytesIO
import uuid

import pandas as pd
import pytest

from app.core.config import settings
from app.ml.detector import AnomalyDetector
from app.models.dataset import Dataset


def _add_dataset(db_session, path, *, row_count, columns, columns_metadata=None):
    dataset = Dataset(
        id=str(uuid.uuid4()),
        filename=path.name,
        original_filename=path.name,
        file_path=str(path),
        file_size_bytes=path.stat().st_size if path.exists() else 0,
        row_count=row_count,
        column_count=len(columns),
        columns_metadata=columns_metadata or [],
        has_labels=1,
    )
    db_session.add(dataset)
    db_session.commit()
    return dataset


def _traffic_rows(count=40):
    return [
        {
            "Source IP": f"10.0.0.{index + 1}",
            "Destination IP": "10.1.0.1",
            "Timestamp": f"2026-01-01 00:{index:02d}:00",
            "Feature One": float(index),
            "Feature Two": float(index % 7),
            "Label": "PORTSCAN" if index % 8 == 0 else "BENIGN",
        }
        for index in range(count)
    ]


def test_unsupervised_analysis_excludes_labels_and_identifiers(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    path = tmp_path / "traffic.csv"
    pd.DataFrame(_traffic_rows()).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=40,
        columns=_traffic_rows()[0].keys(),
    )

    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "mode": "unsupervised",
            "selected_features": [
                "Feature One",
                "Feature Two",
                "Source IP",
                "Destination IP",
                "Timestamp",
                "Label",
            ],
        },
    )

    assert response.status_code == 200
    result = response.json()
    assert result["pipeline_type"] == "Unsupervised (Isolation Forest)"
    assert result["summary_metrics"]["features_used"] == ["Feature One", "Feature Two"]
    assert result["summary_metrics"]["classification_model_id"] is None
    assert result["summary_metrics"]["risk_scoring_method"] == "Isolation Forest normalized outlier score"

    alerts = client.get(f"/api/alerts?dataset_id={dataset.id}")
    assert alerts.status_code == 200
    labels = {alert["predicted_label"] for alert in alerts.json()["alerts"]}
    assert labels
    assert labels <= {"ANOMALY", "BENIGN"}


def test_unsupervised_mode_rejects_a_classifier_id(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    path = tmp_path / "traffic.csv"
    pd.DataFrame(_traffic_rows()).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=40,
        columns=_traffic_rows()[0].keys(),
    )
    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "model_id": "unexpected-model",
            "mode": "unsupervised",
        },
    )

    assert response.status_code == 400
    assert "does not accept a classifier" in response.json()["detail"]


@pytest.mark.parametrize("mode", ["supervised", "hybrid"])
def test_classifier_modes_require_an_existing_selected_model(
    client, db_session, monkeypatch, tmp_path, mode
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    path = tmp_path / "traffic.csv"
    pd.DataFrame(_traffic_rows()).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=40,
        columns=_traffic_rows()[0].keys(),
    )

    response = client.post(
        "/api/analysis/run",
        json={"dataset_id": dataset.id, "mode": mode},
    )

    assert response.status_code == 400
    assert "Select a trained classifier" in response.json()["detail"]


def test_auto_mode_is_not_accepted(client):
    response = client.post(
        "/api/analysis/run",
        json={"dataset_id": "not-used", "mode": "auto"},
    )

    assert response.status_code == 422


def _train_classifier(client, db_session, monkeypatch, tmp_path, rows=None):
    rows = rows or _traffic_rows()
    path = tmp_path / "labeled-traffic.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
    )
    response = client.post(
        "/api/models/train",
        json={
            "dataset_id": dataset.id,
            "target_column": "Label",
            "n_estimators": 10,
            "max_depth": 5,
        },
    )
    assert response.status_code == 200, response.text
    return dataset, response.json()


def test_supervised_analysis_uses_classifier_only(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    dataset, model = _train_classifier(client, db_session, monkeypatch, tmp_path)

    def fail_if_isolation_forest_runs(*args, **kwargs):
        pytest.fail("Supervised analysis must not fit Isolation Forest.")

    monkeypatch.setattr(AnomalyDetector, "fit", fail_if_isolation_forest_runs)

    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "model_id": model["id"],
            "mode": "supervised",
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["pipeline_type"] == "Supervised Classification (random_forest)"
    assert result["summary_metrics"]["classification_model_id"] == model["id"]
    assert result["summary_metrics"]["contamination_parameter"] is None
    assert "not calibrated" in result["summary_metrics"]["risk_scoring_method"]
    assert result["anomalies_detected"] > 0


def test_hybrid_analysis_combines_distinct_classifier_and_isolation_forest_scores(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    dataset, model = _train_classifier(client, db_session, monkeypatch, tmp_path)

    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "model_id": model["id"],
            "mode": "hybrid",
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["pipeline_type"] == "Hybrid (Isolation Forest + random_forest)"
    assert "Maximum of Isolation Forest" in result["summary_metrics"]["risk_scoring_method"]

    exported = client.get(f"/api/analysis/{result['id']}/export-csv")
    assert exported.status_code == 200
    analyzed_rows = pd.read_csv(BytesIO(exported.content))
    expected_scores = analyzed_rows[
        ["_isolation_forest_score", "_classifier_threat_score"]
    ].max(axis=1)
    assert (analyzed_rows["_hybrid_score"] == expected_scores).all()


@pytest.mark.parametrize("mode", ["supervised", "hybrid"])
def test_classifier_modes_reject_models_without_a_benign_class(
    client, db_session, monkeypatch, tmp_path, mode
):
    rows = _traffic_rows()
    for row in rows:
        row["Label"] = "PORTSCAN" if int(row["Feature One"]) % 2 == 0 else "DOS"
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    dataset, model = _train_classifier(
        client, db_session, monkeypatch, tmp_path, rows=rows
    )

    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "model_id": model["id"],
            "mode": mode,
        },
    )

    assert response.status_code == 422
    assert "no recognized benign class" in response.json()["detail"]


def test_training_rejects_missing_or_blank_target_labels(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    rows = _traffic_rows()
    rows[0]["Label"] = ""
    rows[1]["Label"] = None
    path = tmp_path / "missing-labels.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
    )

    response = client.post(
        "/api/models/train",
        json={"dataset_id": dataset.id, "target_column": "Label"},
    )

    assert response.status_code == 400
    assert "contains missing or blank labels" in response.json()["detail"]


def test_analysis_and_training_reject_rows_over_the_configured_limit(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "MAX_ANALYSIS_ROWS", 2)
    path = tmp_path / "oversized.csv"
    dataset = _add_dataset(
        db_session,
        path,
        row_count=3,
        columns=["Feature One", "Feature Two"],
    )

    analysis = client.post(
        "/api/analysis/run",
        json={"dataset_id": dataset.id, "mode": "unsupervised"},
    )
    training = client.post(
        "/api/models/train",
        json={"dataset_id": dataset.id},
    )

    assert analysis.status_code == 413
    assert training.status_code == 413


def test_analysis_and_training_detect_row_limit_when_dataset_metadata_is_stale(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "MAX_ANALYSIS_ROWS", 2)
    rows = _traffic_rows(3)
    path = tmp_path / "stale-row-count.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=1,
        columns=rows[0].keys(),
    )

    analysis = client.post(
        "/api/analysis/run",
        json={"dataset_id": dataset.id, "mode": "unsupervised"},
    )
    training = client.post(
        "/api/models/train",
        json={"dataset_id": dataset.id},
    )

    assert analysis.status_code == 413
    assert training.status_code == 413


def test_training_excludes_labels_and_identifiers_from_requested_features(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    rows = _traffic_rows(40)
    path = tmp_path / "training.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
    )

    response = client.post(
        "/api/models/train",
        json={
            "dataset_id": dataset.id,
            "target_column": "Label",
            "feature_columns": [
                "Feature One",
                "Feature Two",
                "Source IP",
                "Destination IP",
                "Timestamp",
                "Label",
            ],
            "n_estimators": 10,
        },
    )

    assert response.status_code == 200
    assert set(response.json()["features_used"]) == {"Feature One", "Feature Two"}


def _custom_target_rows(count=40):
    rows = _traffic_rows(count)
    for row in rows:
        row["attack_outcome"] = row.pop("Label")
    return rows


def test_training_excludes_a_nonstandard_selected_target_from_features_and_explanations(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    rows = _custom_target_rows()
    path = tmp_path / "custom-target.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
    )

    trained = client.post(
        "/api/models/train",
        json={
            "dataset_id": dataset.id,
            "target_column": "attack_outcome",
            "feature_columns": ["Feature One", "Feature Two", "attack_outcome"],
            "n_estimators": 10,
            "max_depth": 5,
        },
    )

    assert trained.status_code == 200, trained.text
    model = trained.json()
    assert model["target_column"] == "attack_outcome"
    assert set(model["classes"]) == {"BENIGN", "PORTSCAN"}
    assert set(model["features_used"]) == {"Feature One", "Feature Two"}
    assert "attack_outcome" not in {
        item["feature"] for item in model["feature_importances"]
    }

    analysis = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "model_id": model["id"],
            "mode": "supervised",
        },
    )
    assert analysis.status_code == 200, analysis.text
    assert analysis.json()["summary_metrics"]["features_used"] == [
        "Feature One",
        "Feature Two",
    ]

    alerts = client.get(f"/api/alerts?dataset_id={dataset.id}")
    assert alerts.status_code == 200
    for alert in alerts.json()["alerts"]:
        assert "attack_outcome" not in (alert["features_payload"] or {})
        assert all(
            item["feature"] != "attack_outcome"
            for item in (alert["top_explanations"] or [])
        )


def test_unsupervised_analysis_excludes_explicit_custom_target_from_features_and_explanations(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    rows = _custom_target_rows()
    path = tmp_path / "custom-target-unsupervised.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
    )

    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "mode": "unsupervised",
            "label_column": "attack_outcome",
            "selected_features": [
                "Feature One",
                "Feature Two",
                "attack_outcome",
            ],
        },
    )

    assert response.status_code == 200, response.text
    result = response.json()
    assert result["summary_metrics"]["features_used"] == [
        "Feature One",
        "Feature Two",
    ]
    alerts = client.get(f"/api/alerts?dataset_id={dataset.id}")
    assert alerts.status_code == 200
    for alert in alerts.json()["alerts"]:
        assert alert["predicted_label"] in {"ANOMALY", "BENIGN"}
        assert "attack_outcome" not in (alert["features_payload"] or {})
        assert all(
            item["feature"] != "attack_outcome"
            for item in (alert["top_explanations"] or [])
        )


def test_unsupervised_analysis_excludes_custom_target_marked_in_dataset_metadata(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    rows = _custom_target_rows()
    path = tmp_path / "metadata-target.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
        columns_metadata=[
            {"name": "attack_outcome", "suggested_role": "target"},
        ],
    )

    response = client.post(
        "/api/analysis/run",
        json={"dataset_id": dataset.id, "mode": "unsupervised"},
    )

    assert response.status_code == 200, response.text
    assert response.json()["summary_metrics"]["features_used"] == [
        "Feature One",
        "Feature Two",
    ]


def test_unsupervised_analysis_rejects_an_unknown_explicit_label_column(
    client, db_session, monkeypatch, tmp_path
):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    rows = _custom_target_rows()
    path = tmp_path / "missing-target.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    dataset = _add_dataset(
        db_session,
        path,
        row_count=len(rows),
        columns=rows[0].keys(),
    )

    response = client.post(
        "/api/analysis/run",
        json={
            "dataset_id": dataset.id,
            "mode": "unsupervised",
            "label_column": "not_a_dataset_column",
        },
    )

    assert response.status_code == 422
    assert "was not found in the dataset" in response.json()["detail"]


def test_unsupported_model_algorithm_is_rejected_as_invalid_input(client):
    response = client.post(
        "/api/models/train",
        json={"dataset_id": "not-used", "algorithm": "isolation_forest"},
    )

    assert response.status_code == 422
