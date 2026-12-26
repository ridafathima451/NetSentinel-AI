from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session
from app.db.session import get_db
from app.models.analysis import AnalysisJob
from app.models.dataset import Dataset
from app.models.model_record import TrainedModel
from app.models.alert import Alert
from app.schemas.analysis import ReportHistoryItem
from app.services.report_generator import ReportGenerator
from app.services.storage import (
    StorageError,
    StorageNotFoundError,
    StoragePathError,
    storage,
)

router = APIRouter(prefix="/reports", tags=["Reports & Exports"])


def _csv_export_availability(job: AnalysisJob) -> tuple[bool, str | None]:
    if job.status != "COMPLETED":
        return False, "CSV export is available only after analysis completes."
    if not job.results_csv_path:
        return False, "No CSV export was recorded for this analysis."
    try:
        storage.ensure_available(job.results_csv_path, area="reports")
    except StorageNotFoundError:
        return False, "CSV export file is missing from configured storage."
    except StoragePathError:
        return False, "CSV export path is outside configured report storage."
    except StorageError:
        return False, "CSV export is unavailable from configured storage."
    return True, None


@router.get("/history", response_model=list[ReportHistoryItem])
def get_report_history(db: Session = Depends(get_db)):
    """Lists analysis history with availability for the supported HTML and CSV outputs."""
    jobs = (
        db.query(AnalysisJob, Dataset.original_filename)
        .outerjoin(Dataset, AnalysisJob.dataset_id == Dataset.id)
        .order_by(AnalysisJob.created_at.desc())
        .all()
    )
    history = []
    for job, dataset_name in jobs:
        csv_available, csv_reason = _csv_export_availability(job)
        html_available = job.status == "COMPLETED" and dataset_name is not None
        if html_available:
            html_reason = None
        elif job.status != "COMPLETED":
            html_reason = "HTML report is available only after analysis completes."
        else:
            html_reason = "The associated dataset record is unavailable."
        history.append(
            ReportHistoryItem(
                id=job.id,
                dataset_id=job.dataset_id,
                dataset_name=dataset_name,
                pipeline_type=job.pipeline_type,
                status=job.status,
                total_records=job.total_records,
                anomalies_detected=job.anomalies_detected,
                created_at=job.created_at,
                html_report_available=html_available,
                html_report_reason=html_reason,
                csv_export_available=csv_available,
                csv_export_reason=csv_reason,
            )
        )
    return history


@router.get("/analysis/{analysis_id}/html", response_class=HTMLResponse)
def get_html_report(analysis_id: str, db: Session = Depends(get_db)):
    """Generates an executive / analyst incident report as a styled standalone HTML page."""
    job = db.query(AnalysisJob).filter(AnalysisJob.id == analysis_id).first()
    if not job:
        raise HTTPException(status_code=404, detail="Analysis job not found.")
    if job.status != "COMPLETED":
        raise HTTPException(
            status_code=409,
            detail="HTML report is available only after analysis completes.",
        )

    dataset = db.query(Dataset).filter(Dataset.id == job.dataset_id).first()
    if not dataset:
        raise HTTPException(status_code=404, detail="Associated dataset not found.")

    model_info = None
    if job.model_id:
        m = db.query(TrainedModel).filter(TrainedModel.id == job.model_id).first()
        if m:
            model_info = {
                "algorithm": m.algorithm,
                "accuracy": m.accuracy,
                "f1_macro": m.f1_macro,
                "precision_macro": m.precision_macro,
                "recall_macro": m.recall_macro,
            }

    alerts = db.query(Alert).filter(Alert.analysis_id == job.id).order_by(Alert.anomaly_score.desc()).limit(50).all()
    alerts_data = [
        {
            "id": a.id,
            "timestamp_str": a.timestamp_str,
            "source_ip": a.source_ip,
            "destination_ip": a.destination_ip,
            "source_port": a.source_port,
            "destination_port": a.destination_port,
            "risk_level": a.risk_level,
            "anomaly_score": a.anomaly_score,
            "predicted_label": a.predicted_label,
            "status": a.status,
        }
        for a in alerts
    ]

    html_content = ReportGenerator.generate_html_report(
        analysis_job={
            "id": job.id,
            "pipeline_type": job.pipeline_type,
            "total_records": job.total_records,
            "anomalies_detected": job.anomalies_detected,
            "summary_metrics": job.summary_metrics,
        },
        dataset={
            "original_filename": dataset.original_filename,
            "row_count": dataset.row_count,
            "column_count": dataset.column_count,
        },
        model_info=model_info,
        alerts=alerts_data,
    )

    return HTMLResponse(content=html_content)

