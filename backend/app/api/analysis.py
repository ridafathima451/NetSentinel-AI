import logging
import time
import uuid
import pandas as pd
import numpy as np
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session
from sqlalchemy import func
from app.core.config import settings
from app.core.limits import limit_heavy_requests
from app.db.session import get_db
from app.models.dataset import Dataset
from app.models.analysis import AnalysisJob
from app.models.model_record import TrainedModel
from app.models.alert import Alert
from app.schemas.analysis import AnalysisRequest, AnalysisJobResponse, DashboardStats
from app.ml.preprocessor import (
    BENIGN_LABELS,
    clean_column_names,
    identify_columns,
    select_candidate_features,
    TrafficPreprocessor,
)
from app.ml.detector import AnomalyDetector, risk_levels_from_scores
from app.ml.explainability import ExplainabilityEngine
from app.ml.correlation import CorrelationEngine
from app.models.investigation import Investigation, InvestigationNote
from app.services.storage import StorageError, StorageNotFoundError, StoragePathError, storage

router = APIRouter(prefix="/analysis", tags=["Traffic Analysis & Anomaly Detection"])
logger = logging.getLogger("netsentinel.api.analysis")

@router.post(
    "/run",
    response_model=AnalysisJobResponse,
    dependencies=[Depends(limit_heavy_requests)],
)
def run_analysis(payload: AnalysisRequest, db: Session = Depends(get_db)):
    """Executes the anomaly detection and traffic classification pipeline."""
    start_time = time.time()
    dataset = db.query(Dataset).filter(Dataset.id == payload.dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    if dataset.row_count > settings.MAX_ANALYSIS_ROWS:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Dataset exceeds the analysis limit of "
                f"{settings.MAX_ANALYSIS_ROWS:,} rows."
            ),
        )

    try:
        with storage.open_binary(dataset.file_path) as source:
            df = pd.read_csv(source, nrows=settings.MAX_ANALYSIS_ROWS + 1)
    except StorageNotFoundError:
        raise HTTPException(status_code=404, detail="Dataset file is missing from configured storage.")
    except StoragePathError:
        raise HTTPException(status_code=403, detail="Dataset file is outside the configured storage root.")
    except StorageError:
        raise HTTPException(status_code=503, detail="Dataset storage is temporarily unavailable.")
    if len(df) > settings.MAX_ANALYSIS_ROWS:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Dataset exceeds the analysis limit of "
                f"{settings.MAX_ANALYSIS_ROWS:,} rows."
            ),
        )
    df = clean_column_names(df)

    roles = identify_columns(df)
    if payload.mode == "unsupervised" and payload.model_id:
        raise HTTPException(
            status_code=400,
            detail="Unsupervised mode does not accept a classifier. Remove model_id or choose supervised/hybrid mode.",
        )
    if payload.mode == "supervised" and payload.label_column is not None:
        raise HTTPException(
            status_code=400,
            detail="Supervised mode uses the selected classifier's stored features; label_column is only for unsupervised or hybrid analysis.",
        )
    if payload.mode == "supervised" and payload.selected_features is not None:
        raise HTTPException(
            status_code=400,
            detail="Supervised mode uses the selected classifier's trained features; omit selected_features.",
        )

    explicit_label_column = payload.label_column.strip() if payload.label_column else None
    if payload.label_column is not None and not explicit_label_column:
        raise HTTPException(
            status_code=422,
            detail="label_column cannot be blank. Provide an exact dataset column name.",
        )
    if explicit_label_column and explicit_label_column not in df.columns:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Label column '{explicit_label_column}' was not found in the dataset. "
                "Choose an exact column name or omit label_column."
            ),
        )
    metadata_label_columns: set[str] = set()
    if payload.mode in {"unsupervised", "hybrid"}:
        metadata_label_columns = {
            column.get("name")
            for column in dataset.columns_metadata or []
            if isinstance(column, dict)
            and column.get("suggested_role") == "target"
            and isinstance(column.get("name"), str)
        }
        missing_metadata_labels = metadata_label_columns - set(df.columns)
        if missing_metadata_labels:
            raise HTTPException(
                status_code=422,
                detail=(
                    "Dataset metadata identifies a label column that is missing from the stored file. "
                    "Refresh the dataset metadata or select a compatible dataset."
                ),
            )
    label_columns = metadata_label_columns | {roles["label_col"]}
    if explicit_label_column:
        label_columns.add(explicit_label_column)

    trained_model = None
    model_obj = None
    model_prep = None
    classifier_features: list[str] = []
    X_sup = None
    supervised_preds = None
    classifier_is_anomaly = None
    classifier_threat_scores = None
    if payload.mode in {"supervised", "hybrid"} and not payload.model_id:
        raise HTTPException(
            status_code=400,
            detail="Select a trained classifier for supervised or hybrid analysis.",
        )

    if payload.mode in {"supervised", "hybrid"}:
        trained_model = db.query(TrainedModel).filter(TrainedModel.id == payload.model_id).first()
        if not trained_model:
            raise HTTPException(status_code=404, detail="Trained model not found.")
        if trained_model.task_type != "classification":
            raise HTTPException(
                status_code=422,
                detail="The selected model is not a supervised classifier. Train or select a classification model.",
            )
        try:
            with storage.open_binary(trained_model.artifact_path) as artifact:
                bundle = TrainedModel.load_artifact(artifact)
            model_obj = bundle["model"]
            model_prep = bundle["preprocessor"]
        except Exception as e:
            logger.warning("Selected model artifact could not be loaded (%s)", type(e).__name__)
            raise HTTPException(
                status_code=503,
                detail="The selected classifier artifact is missing or unreadable. Restore it or train a replacement model.",
            ) from e

        classifier_features = getattr(model_prep, "feature_cols", None) or []
        if not classifier_features:
            raise HTTPException(
                status_code=503,
                detail="The selected classifier artifact has no trained feature schema. Retrain the classifier.",
            )
        missing_features = [name for name in classifier_features if name not in df.columns]
        if missing_features:
            raise HTTPException(
                status_code=422,
                detail=(
                    "The dataset is missing features required by the selected classifier. "
                    "Use a compatible dataset or retrain the classifier."
                ),
            )
        if not hasattr(model_obj, "classes_") or not hasattr(model_obj, "predict_proba"):
            raise HTTPException(
                status_code=503,
                detail="The selected classifier cannot provide class probabilities. Retrain it with a supported classifier.",
            )

        model_classes = [str(label).strip() for label in model_obj.classes_]
        normalized_benign_labels = {
            str(label).strip().casefold() for label in BENIGN_LABELS
        }
        benign_class_indices = [
            index
            for index, label in enumerate(model_classes)
            if label.casefold() in normalized_benign_labels
        ]
        if not benign_class_indices:
            raise HTTPException(
                status_code=422,
                detail=(
                    "The selected classifier has no recognized benign class "
                    "(for example BENIGN, Normal, or 0). Retrain with labeled benign and non-benign traffic."
                ),
            )
        try:
            X_sup = model_prep.transform(df)
            supervised_preds = model_obj.predict(X_sup)
            probabilities = np.asarray(model_obj.predict_proba(X_sup), dtype=float)
        except Exception as e:
            logger.warning("Selected classifier inference failed (%s)", type(e).__name__)
            raise HTTPException(
                status_code=503,
                detail="The selected classifier could not process this dataset. Verify its artifact or retrain it.",
            ) from e
        if probabilities.ndim != 2 or probabilities.shape != (len(df), len(model_classes)):
            raise HTTPException(
                status_code=503,
                detail="The selected classifier returned invalid class probabilities. Retrain the classifier.",
            )
        benign_probability = probabilities[:, benign_class_indices].sum(axis=1)
        classifier_threat_scores = np.round(
            np.clip(1.0 - benign_probability, 0.0, 1.0),
            4,
        )
        classifier_is_anomaly = np.asarray(
            [
                0 if str(label).strip().casefold() in normalized_benign_labels else 1
                for label in supervised_preds
            ],
            dtype=int,
        )

    feature_cols = select_candidate_features(
        roles["candidate_features"],
        payload.selected_features,
        excluded_features={column for column in label_columns if column},
    )
    if payload.mode in {"unsupervised", "hybrid"} and len(feature_cols) < 2:
        raise HTTPException(status_code=400, detail="At least 2 feature columns are required for analysis.")

    if payload.mode == "supervised":
        used_feats = classifier_features
    else:
        preprocessor = TrafficPreprocessor()
        X, used_feats = preprocessor.fit_transform(df, feature_cols)

    isolation_forest_anomaly = None
    isolation_forest_scores = None
    if payload.mode in {"unsupervised", "hybrid"}:
        detector = AnomalyDetector(contamination=payload.contamination)
        detector.fit(X)
        isolation_forest_anomaly, isolation_forest_scores, _ = detector.score_samples(X)

    if payload.mode == "unsupervised":
        is_anomaly = isolation_forest_anomaly
        anomaly_scores = isolation_forest_scores
        risk_levels = risk_levels_from_scores(anomaly_scores, is_anomaly)
        pipeline_type = "Unsupervised (Isolation Forest)"
        risk_scoring_method = "Isolation Forest normalized outlier score"
    elif payload.mode == "supervised":
        is_anomaly = classifier_is_anomaly
        anomaly_scores = classifier_threat_scores
        risk_levels = risk_levels_from_scores(anomaly_scores, is_anomaly)
        pipeline_type = f"Supervised Classification ({trained_model.algorithm})"
        risk_scoring_method = (
            "Classifier-estimated probability of a non-benign class; not calibrated"
        )
    else:
        is_anomaly = np.maximum(isolation_forest_anomaly, classifier_is_anomaly)
        anomaly_scores = np.maximum(isolation_forest_scores, classifier_threat_scores)
        risk_levels = risk_levels_from_scores(anomaly_scores, is_anomaly)
        pipeline_type = f"Hybrid (Isolation Forest + {trained_model.algorithm})"
        risk_scoring_method = (
            "Maximum of Isolation Forest normalized outlier score and classifier-estimated "
            "non-benign probability; not calibrated"
        )

    # 3. Fit explainability engine baseline
    explainer = ExplainabilityEngine(feature_names=used_feats)
    explainer.fit_baseline(df, used_feats)

    # Build analysis job record
    job_id = str(uuid.uuid4())
    alerts_to_create = []

    # Iterate and build alerts for anomalous or high-risk flows
    for idx in range(len(df)):
        anomaly_flag = int(is_anomaly[idx])
        score = float(anomaly_scores[idx])
        risk = risk_levels[idx]

        # Determine predicted label
        pred_label = (
            str(supervised_preds[idx])
            if supervised_preds is not None
            else "ANOMALY" if anomaly_flag == 1 else "BENIGN"
        )

        # Generate alerts for flagged anomalies or critical/high risk events
        if anomaly_flag == 1 or risk in ["CRITICAL", "HIGH", "MEDIUM"]:
            sample_dict = df.iloc[idx].to_dict()
            explanations = explainer.explain_sample(sample_dict, top_k=4)

            src_ip = str(sample_dict.get(roles["src_ip_col"], "")) if roles["src_ip_col"] else None
            dst_ip = str(sample_dict.get(roles["dst_ip_col"], "")) if roles["dst_ip_col"] else None
            src_p = int(sample_dict.get(roles["src_port_col"])) if roles["src_port_col"] and pd.notna(sample_dict.get(roles["src_port_col"])) else None
            dst_p = int(sample_dict.get(roles["dst_port_col"])) if roles["dst_port_col"] and pd.notna(sample_dict.get(roles["dst_port_col"])) else None
            proto = str(sample_dict.get(roles["protocol_col"], "")) if roles["protocol_col"] else None
            ts_str = str(sample_dict.get(roles["timestamp_col"], "")) if roles["timestamp_col"] else None

            # Compact feature summary for fast UI rendering
            feats_summary = {k: round(float(v), 2) if isinstance(v, (int, float, np.number)) else str(v)
                             for k, v in list(sample_dict.items())[:6] if k in used_feats}

            alert = Alert(
                id=str(uuid.uuid4()),
                analysis_id=job_id,
                dataset_id=dataset.id,
                row_index=idx,
                timestamp_str=ts_str,
                source_ip=src_ip,
                destination_ip=dst_ip,
                source_port=src_p,
                destination_port=dst_p,
                protocol=proto,
                predicted_label=pred_label,
                anomaly_score=score,
                is_anomaly=anomaly_flag,
                risk_level=risk,
                status="NEW",
                features_payload=feats_summary,
                top_explanations=explanations,
            )
            alerts_to_create.append(alert)

    # Save export results CSV
    results_df = df.copy()
    results_df["_anomaly_score"] = anomaly_scores
    results_df["_is_anomaly"] = is_anomaly
    results_df["_risk_level"] = risk_levels
    if isolation_forest_scores is not None:
        results_df["_isolation_forest_score"] = isolation_forest_scores
        results_df["_isolation_forest_anomaly"] = isolation_forest_anomaly
    if supervised_preds is not None:
        results_df["_supervised_prediction"] = supervised_preds
        results_df["_classifier_threat_score"] = classifier_threat_scores
    if payload.mode == "hybrid":
        results_df["_hybrid_score"] = anomaly_scores

    results_csv_filename = f"analysis_results_{job_id[:8]}.csv"
    results_csv_path = storage.persist_bytes(
        results_df.to_csv(index=False).encode("utf-8"),
        f"reports/{results_csv_filename}",
    )

    exec_time = round(time.time() - start_time, 2)
    crit_count = sum(1 for a in alerts_to_create if a.risk_level == "CRITICAL")
    high_count = sum(1 for a in alerts_to_create if a.risk_level == "HIGH")
    med_count = sum(1 for a in alerts_to_create if a.risk_level == "MEDIUM")
    low_count = sum(1 for a in alerts_to_create if a.risk_level == "LOW")

    job = AnalysisJob(
        id=job_id,
        dataset_id=dataset.id,
        model_id=trained_model.id if trained_model else None,
        pipeline_type=pipeline_type,
        status="COMPLETED",
        total_records=len(df),
        anomalies_detected=int(is_anomaly.sum()),
        high_risk_count=crit_count + high_count,
        medium_risk_count=med_count,
        low_risk_count=low_count,
        execution_time_seconds=exec_time,
        summary_metrics={
            "contamination_parameter": (
                payload.contamination if payload.mode in {"unsupervised", "hybrid"} else None
            ),
            "features_used_count": len(used_feats),
            "features_used": used_feats,
            "alerts_generated": len(alerts_to_create),
            "risk_scoring_method": risk_scoring_method,
            "classification_model_id": trained_model.id if trained_model else None,
        },
        results_csv_path=str(results_csv_path),
    )

    db.add(job)
    db.commit()

    # Bulk insert alerts
    if alerts_to_create:
        db.bulk_save_objects(alerts_to_create)
        db.commit()

        # Run Correlation Engine to propose initial Investigations
        incidents = CorrelationEngine.correlate_alerts(alerts_to_create[:100])
        for inc_data in incidents[:5]:
            inc = Investigation(
                id=str(uuid.uuid4()),
                title=inc_data["title"],
                summary=inc_data["summary"],
                status="OPEN",
                priority=inc_data["priority"],
                correlation_reason=inc_data["correlation_reason"],
                target_entity=inc_data["target_entity"],
            )
            db.add(inc)
            db.commit()
            db.refresh(inc)

            # Add auto note
            note = InvestigationNote(
                id=str(uuid.uuid4()),
                investigation_id=inc.id,
                author="NetSentinel Correlation Engine",
                content=f"Automated incident correlation triggered. {inc_data['summary']}",
                note_type="SYSTEM",
            )
            db.add(note)
            db.commit()

    db.refresh(job)

    return AnalysisJobResponse(
        id=job.id,
        dataset_id=job.dataset_id,
        pipeline_type=job.pipeline_type,
        status=job.status,
        total_records=job.total_records,
        anomalies_detected=job.anomalies_detected,
        high_risk_count=job.high_risk_count,
        medium_risk_count=job.medium_risk_count,
        low_risk_count=job.low_risk_count,
        execution_time_seconds=job.execution_time_seconds,
        summary_metrics=job.summary_metrics,
        created_at=job.created_at,
        error_message=job.error_message,
    )

@router.get("/dashboard", response_model=DashboardStats)
def get_dashboard_stats(db: Session = Depends(get_db)):
    """Computes real metrics aggregated strictly from genuine database records."""
    completed_totals = (
        db.query(
            func.sum(AnalysisJob.total_records),
            func.sum(AnalysisJob.anomalies_detected),
        )
        .filter(AnalysisJob.status == "COMPLETED")
        .one()
    )
    total_records = completed_totals[0] or 0
    total_anomalies = completed_totals[1] or 0
    running_jobs = (
        db.query(AnalysisJob)
        .filter(AnalysisJob.status.in_(("RUNNING", "PROCESSING")))
        .count()
    )
    high_risk_alerts = db.query(Alert).filter(Alert.risk_level.in_(["CRITICAL", "HIGH"])).count()
    active_models = db.query(TrainedModel).count()
    datasets_cnt = db.query(Dataset).count()

    last_job = db.query(AnalysisJob).order_by(AnalysisJob.created_at.desc()).first()
    last_time = last_job.created_at if last_job else None

    # Traffic class distribution from real alerts
    class_counts = db.query(Alert.predicted_label, func.count(Alert.id)).group_by(Alert.predicted_label).all()
    class_dist = [{"name": c[0], "count": c[1]} for c in class_counts]

    # Risk level distribution
    risk_counts = db.query(Alert.risk_level, func.count(Alert.id)).group_by(Alert.risk_level).all()
    risk_dist = [{"level": r[0], "count": r[1]} for r in risk_counts]

    # Score bins (0.0-0.2, 0.2-0.4, 0.4-0.6, 0.6-0.8, 0.8-1.0)
    alerts = db.query(Alert.anomaly_score).limit(1000).all()
    bins = [0, 0, 0, 0, 0]
    for (s,) in alerts:
        if s < 0.2:
            bins[0] += 1
        elif s < 0.4:
            bins[1] += 1
        elif s < 0.6:
            bins[2] += 1
        elif s < 0.8:
            bins[3] += 1
        else:
            bins[4] += 1

    score_bins = [
        {"bin": "0.0 - 0.2", "count": bins[0]},
        {"bin": "0.2 - 0.4", "count": bins[1]},
        {"bin": "0.4 - 0.6", "count": bins[2]},
        {"bin": "0.6 - 0.8", "count": bins[3]},
        {"bin": "0.8 - 1.0", "count": bins[4]},
    ]

    # Recent analysis timeline trend
    recent_jobs = db.query(AnalysisJob).order_by(AnalysisJob.created_at.desc()).limit(10).all()
    timeline = []
    for j in reversed(recent_jobs):
        timeline.append({
            "timestamp": j.created_at.strftime("%H:%M:%S"),
            "total_records": j.total_records,
            "anomalies": j.anomalies_detected,
            "high_risk": j.high_risk_count,
        })

    return DashboardStats(
        total_records_analyzed=int(total_records),
        total_anomalies_detected=int(total_anomalies),
        completed_records_analyzed=int(total_records),
        completed_anomalies_detected=int(total_anomalies),
        running_analysis_jobs=running_jobs,
        high_risk_alerts=high_risk_alerts,
        active_models_count=active_models,
        datasets_count=datasets_cnt,
        last_analysis_time=last_time,
        traffic_class_distribution=class_dist,
        risk_level_distribution=risk_dist,
        anomaly_score_bins=score_bins,
        timeline_trend=timeline,
    )

@router.get("/{job_id}/export-csv")
def export_analysis_csv(job_id: str, db: Session = Depends(get_db)):
    """Downloads the stored CSV containing analyzed rows and prediction metadata."""
    job = db.query(AnalysisJob).filter(AnalysisJob.id == job_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Analysis job not found.")
    if job.status != "COMPLETED":
        raise HTTPException(
            status_code=409,
            detail="CSV export is available only after analysis completes.",
        )
    if not job.results_csv_path:
        raise HTTPException(
            status_code=404,
            detail="No CSV export was recorded for this analysis.",
        )

    try:
        content = storage.read_bytes(job.results_csv_path, area="reports")
    except StorageNotFoundError:
        raise HTTPException(
            status_code=404,
            detail="CSV export file is missing from configured storage.",
        )
    except StoragePathError:
        raise HTTPException(
            status_code=403,
            detail="CSV export path is outside configured report storage.",
        )
    except StorageError:
        raise HTTPException(
            status_code=503,
            detail="CSV export is temporarily unavailable from configured storage.",
        )
    return Response(
        content=content,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="netsentinel_analysis_{job.id[:8]}.csv"'},
    )
