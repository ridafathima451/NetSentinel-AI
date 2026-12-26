from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from app.core.config import settings
from app.core.auth import require_authenticated_user
from app.db.session import engine, get_db
from app.models.dataset import Dataset
from app.models.model_record import TrainedModel
from app.models.analysis import AnalysisJob
from app.models.alert import Alert
from app.services.monitoring_adapter import monitoring_adapter

router = APIRouter(tags=["System & Health"])

@router.get("/health")
def health_check(db: Session = Depends(get_db)):
    """Validates backend service and database connectivity."""
    db_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail="Database is temporarily unavailable.",
        ) from exc

    return {
        "status": "online",
        "service": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "database_connected": True,
    }

@router.get("/system/status", dependencies=[Depends(require_authenticated_user)])
def get_system_status(db: Session = Depends(get_db)):
    """Returns comprehensive system metrics, model availability, and configuration status."""
    try:
        db.execute(text("SELECT 1"))
        dataset_count = db.query(Dataset).count()
        model_count = db.query(TrainedModel).count()
        analysis_count = db.query(AnalysisJob).count()
        alert_count = db.query(Alert).count()
    except SQLAlchemyError as exc:
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail="System status is temporarily unavailable because the database could not be queried.",
        ) from exc

    gemini_configured = bool(settings.GEMINI_API_KEY and settings.GEMINI_API_KEY.strip())

    return {
        "project_name": settings.PROJECT_NAME,
        "version": settings.VERSION,
        "database": {
            "type": engine.dialect.name,
            "connected": True,
        },
        "inventory": {
            "datasets_count": dataset_count,
            "trained_models_count": model_count,
            "analyses_executed": analysis_count,
            "total_alerts": alert_count,
        },
        "integrations": {
            "gemini_api_configured": gemini_configured,
            "gemini_model": "gemini-2.5-flash" if gemini_configured else "None (Local Fallback Active)",
        },
        "monitoring": monitoring_adapter.get_status(),
        "limitations": [
            "NetSentinel AI is an educational / research triage tool, not a certified production SIEM/EDR.",
            "Predictions are derived from statistical model evaluations and require human analyst validation.",
            "No live network traffic is intercepted without explicit system privileges and authorized configuration."
        ]
    }
