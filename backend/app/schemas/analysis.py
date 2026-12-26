from typing import Any, Literal
from datetime import datetime
from pydantic import BaseModel, Field

class AnalysisRequest(BaseModel):
    dataset_id: str
    model_id: str | None = None
    mode: Literal["supervised", "unsupervised", "hybrid"]
    contamination: float = Field(default=0.05, ge=0.001, le=0.5)
    selected_features: list[str] | None = None
    label_column: str | None = Field(default=None, min_length=1)

class AnalysisJobResponse(BaseModel):
    id: str
    dataset_id: str
    pipeline_type: str
    status: str
    total_records: int
    anomalies_detected: int
    high_risk_count: int
    medium_risk_count: int
    low_risk_count: int
    execution_time_seconds: float
    summary_metrics: dict[str, Any] | None = None
    created_at: datetime
    error_message: str | None = None


class ReportHistoryItem(BaseModel):
    id: str
    dataset_id: str
    dataset_name: str | None = None
    pipeline_type: str
    status: str
    total_records: int
    anomalies_detected: int
    created_at: datetime
    html_report_available: bool
    html_report_reason: str | None = None
    csv_export_available: bool
    csv_export_reason: str | None = None


class DashboardStats(BaseModel):
    total_records_analyzed: int
    total_anomalies_detected: int
    completed_records_analyzed: int
    completed_anomalies_detected: int
    running_analysis_jobs: int
    high_risk_alerts: int
    active_models_count: int
    datasets_count: int
    last_analysis_time: datetime | None = None
    traffic_class_distribution: list[dict[str, Any]] = []
    risk_level_distribution: list[dict[str, Any]] = []
    anomaly_score_bins: list[dict[str, Any]] = []
    timeline_trend: list[dict[str, Any]] = []
