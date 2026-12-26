from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict


EndpointTableState = Literal["complete", "partial", "unavailable", "unsupported"]
EndpointSnapshotState = Literal["complete", "partial", "failed", "unsupported"]
EndpointDiagnosticCode = Literal[
    "incomplete",
    "permission_denied",
    "unsupported",
    "invalid_data",
    "read_error",
]


class EndpointRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_type: Literal["endpoint_snapshot"] = "endpoint_snapshot"
    protocol: Literal["TCP", "UDP"]
    address_family: Literal[4, 6]
    process_id: int | None
    local_address: str
    local_port: int
    remote_address: str | None = None
    remote_port: int | None = None
    tcp_state: int | None = None
    local_scope_id: int | None = None
    remote_scope_id: int | None = None


class EndpointSnapshotDiagnostics(BaseModel):
    reason: str | None = None
    invalid_record_count: int
    duplicate_record_count: int
    dropped_record_count: int
    table_errors: dict[str, EndpointDiagnosticCode]


class EndpointSnapshotResponse(BaseModel):
    source_type: Literal["endpoint_snapshot"] = "endpoint_snapshot"
    status: EndpointSnapshotState
    supported: bool
    complete: bool
    collected_at: datetime | None
    collection_duration_ms: float
    tcp_endpoints: list[EndpointRecordResponse]
    udp_endpoints: list[EndpointRecordResponse]
    table_status: dict[str, EndpointTableState]
    diagnostics: EndpointSnapshotDiagnostics
