from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


TelemetrySource = Literal["windows_interface_counters"]
TelemetryServiceState = Literal[
    "not_started",
    "starting",
    "running",
    "degraded",
    "stopping",
    "stopped",
    "unsupported",
    "unavailable",
]
MeasurementState = Literal[
    "baseline",
    "measured",
    "counter_reset_or_wrap",
    "interval_unavailable",
]


class WindowsTelemetryInterface(BaseModel):
    interface_id: str
    label: str
    operational_status: str
    selectable: bool


class WindowsTelemetryInterfaceListResponse(BaseModel):
    source_type: TelemetrySource = "windows_interface_counters"
    supported: bool
    complete: bool
    status: Literal["available", "partial", "unsupported", "unavailable"]
    interfaces: list[WindowsTelemetryInterface]
    error_code: str | None = None
    message: str | None = None


class WindowsTelemetryStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interface_id: str = Field(
        min_length=20,
        max_length=32,
        pattern=r"^[A-Za-z0-9_-]+$",
    )


class WindowsTelemetryMeasurement(BaseModel):
    source_type: TelemetrySource = "windows_interface_counters"
    measurement_type: Literal["per_interface_counter_delta"] = (
        "per_interface_counter_delta"
    )
    interface_id: str
    interface_label: str
    operational_status: str
    observed_at: datetime
    interval_seconds: float | None
    measurement_status: MeasurementState
    incoming_bytes_per_second: float | None
    outgoing_bytes_per_second: float | None
    incoming_packets_per_second: float | None
    outgoing_packets_per_second: float | None


class WindowsTelemetrySessionResponse(BaseModel):
    source_type: TelemetrySource = "windows_interface_counters"
    supported: bool
    session_state: TelemetryServiceState
    session_active: bool
    selected_interface_id: str | None = None
    selected_interface_label: str | None = None
    selected_interface_status: str | None = None
    selected_interface_available: bool | None
    poll_interval_seconds: float
    started_at: datetime | None = None
    last_poll_at: datetime | None = None
    last_successful_measurement_at: datetime | None = None
    poll_count: int
    poll_error_count: int
    latest_measurement: WindowsTelemetryMeasurement | None = None
    error_code: str | None = None
    message: str | None = None
