import asyncio
import logging
import threading
import time
from typing import Any
from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from app.core.auth import require_authenticated_user, verify_access_token
from app.core.config import settings
from app.core.limits import limit_heavy_requests
from app.schemas.endpoint_snapshot import (
    EndpointDiagnosticCode,
    EndpointRecordResponse,
    EndpointSnapshotDiagnostics,
    EndpointSnapshotResponse,
    EndpointSnapshotState,
    EndpointTableState,
)
from app.schemas.interface_telemetry import (
    WindowsTelemetryInterfaceListResponse,
    WindowsTelemetrySessionResponse,
    WindowsTelemetryStartRequest,
)
from app.services.endpoint_snapshot_collector import (
    CollectorStoppedError,
    EndpointSnapshotCollector,
    EndpointTableSnapshot,
    PollIntervalError,
)
from app.services.monitoring_adapter import (
    live_monitoring_service,
    MonitoringSetupError,
    ScapyLiveTrafficAdapter,
)
from app.services.windows_interface_telemetry_session import (
    TelemetrySessionError,
    WindowsInterfaceTelemetrySession,
)

logger = logging.getLogger("netsentinel.api.monitoring")

router = APIRouter(prefix="/monitoring", tags=["Real-Time Network Monitoring"])
_ENDPOINT_SNAPSHOT_MAX_ENTRIES_PER_TABLE = 1000
_endpoint_snapshot_collector: EndpointSnapshotCollector | None = None
_endpoint_snapshot_collector_lock = threading.Lock()
_interface_telemetry_session: WindowsInterfaceTelemetrySession | None = None
_interface_telemetry_session_lock = threading.Lock()


def get_endpoint_snapshot_collector() -> EndpointSnapshotCollector:
    global _endpoint_snapshot_collector
    with _endpoint_snapshot_collector_lock:
        if _endpoint_snapshot_collector is None:
            _endpoint_snapshot_collector = EndpointSnapshotCollector(
                max_entries_per_table=_ENDPOINT_SNAPSHOT_MAX_ENTRIES_PER_TABLE,
            )
        return _endpoint_snapshot_collector


def get_interface_telemetry_session() -> WindowsInterfaceTelemetrySession:
    global _interface_telemetry_session
    with _interface_telemetry_session_lock:
        if _interface_telemetry_session is None:
            _interface_telemetry_session = WindowsInterfaceTelemetrySession()
        return _interface_telemetry_session


def shutdown_interface_telemetry_session() -> None:
    with _interface_telemetry_session_lock:
        session = _interface_telemetry_session
    if session is not None:
        session.shutdown()


# Request Schemas
class StartSimulationRequest(BaseModel):
    scenario: str = Field("mixed", description="Simulation scenario: mixed, port_scan, ssh_bruteforce, benign")
    speed: float = Field(5.0, ge=1.0, le=50.0, description="Flows generated per second (1 to 50)")
    model_id: str | None = Field(None, description="Optional trained model ID to use for inference")


class StartLiveRequest(BaseModel):
    interface: str = Field(..., description="Network interface name or ID for live packet sniffing")
    model_id: str | None = Field(None, description="Optional trained model ID to use for inference")


# WebSocket Manager for Live Real-Time Telemetry
class WebSocketManager:
    def __init__(self):
        self.active_connections: list[WebSocket] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    async def connect(self, ws: WebSocket, subprotocol: str | None = None):
        await ws.accept(subprotocol=subprotocol)
        self.active_connections.append(ws)
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = asyncio.get_event_loop()
        logger.info(f"WebSocket client connected. Active clients: {len(self.active_connections)}")

    def disconnect(self, ws: WebSocket):
        if ws in self.active_connections:
            self.active_connections.remove(ws)
        logger.info(f"WebSocket client disconnected. Active clients: {len(self.active_connections)}")

    def broadcast_sync(self, message: dict[str, Any]):
        """Thread-safe broadcast callable from background monitoring worker threads."""
        if not self.active_connections:
            return
        if self._loop and not self._loop.is_closed():
            try:
                asyncio.run_coroutine_threadsafe(self._async_broadcast(message), self._loop)
            except Exception as e:
                logger.debug(f"Failed to schedule WebSocket broadcast: {e}")

    async def _async_broadcast(self, message: dict[str, Any]):
        dead = []
        for ws in list(self.active_connections):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            if ws in self.active_connections:
                self.active_connections.remove(ws)


ws_manager = WebSocketManager()
# Connect broadcast callback from live service to WebSocket manager
live_monitoring_service.set_broadcast_callback(ws_manager.broadcast_sync)


@router.get("/status", dependencies=[Depends(require_authenticated_user)])
def get_monitoring_status():
    """Returns current status, capture mode, active statistics, and host prerequisites."""
    status_data = live_monitoring_service.get_status()
    prereqs = ScapyLiveTrafficAdapter.check_prerequisites()
    return {
        **status_data,
        "prerequisites": prereqs,
    }


@router.get("/interfaces", dependencies=[Depends(require_authenticated_user)])
def get_interfaces():
    """Lists available network adapters and their IP/MAC addresses."""
    interfaces = ScapyLiveTrafficAdapter.get_interfaces()
    prereqs = ScapyLiveTrafficAdapter.check_prerequisites()
    return {
        "interfaces": interfaces,
        "prerequisites": prereqs,
    }


@router.post("/start-simulation", dependencies=[Depends(require_authenticated_user)])
def start_simulation(payload: StartSimulationRequest):
    """Starts simulated real-time traffic generation and ML analysis."""
    try:
        result = live_monitoring_service.start_simulation(
            scenario=payload.scenario,
            speed=payload.speed,
            model_id=payload.model_id,
        )
        return {
            "message": f"Simulated traffic monitoring started successfully ({payload.scenario} scenario).",
            "status": result,
        }
    except MonitoringSetupError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except Exception as e:
        logger.error("Error starting simulation (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="Could not start simulated monitoring.")


@router.post("/start-live", dependencies=[Depends(require_authenticated_user)])
def start_live(payload: StartLiveRequest):
    """Starts actual hardware packet capture and real-time ML anomaly detection."""
    try:
        result = live_monitoring_service.start_live(
            interface=payload.interface,
            model_id=payload.model_id,
        )
        return {
            "message": f"Live packet capture started on interface '{payload.interface}'.",
            "status": result,
        }
    except MonitoringSetupError as e:
        raise HTTPException(status_code=503, detail=str(e)) from e
    except RuntimeError as e:
        # Pre-requisite or permission issue
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.error("Error starting live monitoring (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="Could not start live monitoring.")


@router.post("/stop", dependencies=[Depends(require_authenticated_user)])
def stop_monitoring():
    """Stops the active monitoring session (simulated or live)."""
    try:
        result = live_monitoring_service.stop()
        return {
            "message": "Real-time monitoring stopped successfully.",
            "status": result,
        }
    except Exception as e:
        logger.error("Error stopping monitoring (%s)", type(e).__name__)
        raise HTTPException(status_code=500, detail="Could not stop monitoring cleanly.")


@router.get("/telemetry", dependencies=[Depends(require_authenticated_user)])
def get_telemetry():
    """Returns real-time telemetry, including bandwidth, flow rates, and recent flow buffers."""
    return live_monitoring_service.get_telemetry()


def _endpoint_diagnostic_code(code: str) -> EndpointDiagnosticCode:
    if code == "incomplete_snapshot":
        return "incomplete"
    if code == "access_denied":
        return "permission_denied"
    if code == "not_supported":
        return "unsupported"
    if code == "invalid_api_response":
        return "invalid_data"
    return "read_error"


def _endpoint_response_status(
    supported: bool,
    table_snapshots: dict[str, EndpointTableSnapshot],
    complete: bool,
) -> EndpointSnapshotState:
    if not supported:
        return "unsupported"
    if complete:
        return "complete"
    if any(
        snapshot.status in {"complete", "partial"}
        for snapshot in table_snapshots.values()
    ):
        return "partial"
    return "failed"


@router.post(
    "/endpoint-snapshot",
    response_model=EndpointSnapshotResponse,
    dependencies=[
        Depends(require_authenticated_user),
        Depends(limit_heavy_requests),
    ],
)
def request_endpoint_snapshot():
    """Manually reads bounded Windows TCP/UDP endpoint tables; it does not capture packets."""
    collection_started = time.perf_counter()
    collector = get_endpoint_snapshot_collector()
    try:
        result = collector.poll_once()
    except PollIntervalError as exc:
        raise HTTPException(
            status_code=429,
            detail="Please wait before requesting another endpoint snapshot.",
        ) from exc
    except CollectorStoppedError as exc:
        raise HTTPException(
            status_code=503,
            detail="The endpoint snapshot provider is unavailable.",
        ) from exc

    elapsed_ms = round((time.perf_counter() - collection_started) * 1000, 2)
    collector_status = result.status
    table_snapshots = dict(result.table_snapshots)
    status = _endpoint_response_status(
        collector_status.platform_supported,
        table_snapshots,
        result.complete,
    )

    table_status: dict[str, EndpointTableState] = {
        source: snapshot.status
        for source, snapshot in table_snapshots.items()
    }
    table_errors: dict[str, EndpointDiagnosticCode] = {
        source: _endpoint_diagnostic_code(code)
        for source, code in collector_status.source_errors.items()
    }
    for source, snapshot in table_snapshots.items():
        if snapshot.status == "partial" and source not in table_errors:
            table_errors[source] = "incomplete"
        elif snapshot.status == "unavailable" and source not in table_errors:
            table_errors[source] = "read_error"

    if status == "unsupported":
        reason = "Windows endpoint snapshots are only available on Windows."
    elif status == "complete":
        reason = None
    elif status == "partial":
        reason = "Some endpoint tables were unavailable or incomplete; displayed rows may be partial."
    elif collector_status.reason == "Windows IP Helper APIs could not be loaded.":
        reason = "The Windows endpoint provider could not be initialized."
    else:
        reason = "Windows endpoint tables could not be read."

    return EndpointSnapshotResponse(
        status=status,
        supported=collector_status.platform_supported,
        complete=result.complete,
        collected_at=collector_status.last_poll_at,
        collection_duration_ms=elapsed_ms,
        tcp_endpoints=[
            EndpointRecordResponse.model_validate(endpoint)
            for source in ("tcp_ipv4", "tcp_ipv6")
            for endpoint in table_snapshots.get(
                source, EndpointTableSnapshot("unavailable")
            ).endpoints
        ],
        udp_endpoints=[
            EndpointRecordResponse.model_validate(endpoint)
            for source in ("udp_ipv4", "udp_ipv6")
            for endpoint in table_snapshots.get(
                source, EndpointTableSnapshot("unavailable")
            ).endpoints
        ],
        table_status=table_status,
        diagnostics=EndpointSnapshotDiagnostics(
            reason=reason,
            invalid_record_count=collector_status.invalid_record_count,
            duplicate_record_count=collector_status.duplicate_record_count,
            dropped_record_count=collector_status.dropped_record_count,
            table_errors=table_errors,
        ),
    )


@router.get(
    "/windows-interface-telemetry/interfaces",
    response_model=WindowsTelemetryInterfaceListResponse,
    dependencies=[
        Depends(require_authenticated_user),
        Depends(limit_heavy_requests),
    ],
)
def list_windows_interface_telemetry_interfaces():
    """Lists sanitized Windows interface options without starting a telemetry session."""
    return get_interface_telemetry_session().list_interfaces()


@router.post(
    "/windows-interface-telemetry/start",
    response_model=WindowsTelemetrySessionResponse,
    dependencies=[
        Depends(require_authenticated_user),
        Depends(limit_heavy_requests),
    ],
)
def start_windows_interface_telemetry(payload: WindowsTelemetryStartRequest):
    """Starts one explicitly selected, read-only interface counter polling session."""
    try:
        return get_interface_telemetry_session().start(payload.interface_id)
    except TelemetrySessionError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=exc.args[0],
            headers={"X-NetSentinel-Error-Code": exc.error_code},
        ) from exc


@router.get(
    "/windows-interface-telemetry/latest",
    response_model=WindowsTelemetrySessionResponse,
    dependencies=[Depends(require_authenticated_user)],
)
def get_latest_windows_interface_telemetry():
    """Returns the latest cached interface measurement and collector health."""
    return get_interface_telemetry_session().latest()


@router.post(
    "/windows-interface-telemetry/stop",
    response_model=WindowsTelemetrySessionResponse,
    dependencies=[Depends(require_authenticated_user)],
)
def stop_windows_interface_telemetry():
    """Stops the active interface polling session and clears collector baselines."""
    return get_interface_telemetry_session().stop()


@router.websocket("/ws")
async def monitoring_websocket(websocket: WebSocket):
    """
    Real-time WebSocket endpoint for low-latency live telemetry,
    flow event streams, and instant anomaly alerts.
    """
    origin = websocket.headers.get("origin")
    if origin and origin.rstrip("/") not in settings.allowed_origins:
        await websocket.close(code=1008)
        return
    authorization = websocket.headers.get("authorization", "")
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else None
    offered_protocols = [
        item.strip()
        for item in websocket.headers.get("sec-websocket-protocol", "").split(",")
        if item.strip()
    ]
    if token is None and "netsentinel-auth" in offered_protocols:
        token = next(
            (item for item in offered_protocols if item != "netsentinel-auth"),
            None,
        )
    if token is None:
        await websocket.close(code=4401)
        return
    try:
        await asyncio.to_thread(verify_access_token, token)
    except HTTPException as exc:
        await websocket.close(code=4403 if exc.status_code == 403 else 4401)
        return
    await ws_manager.connect(
        websocket,
        subprotocol="netsentinel-auth" if "netsentinel-auth" in offered_protocols else None,
    )

    # Send initial snapshot upon connection
    try:
        await websocket.send_json({
            "type": "INITIAL_STATE",
            "payload": live_monitoring_service.get_telemetry(),
        })

        while True:
            # Keepalive listener for client messages or pings
            data = await websocket.receive_text()
            if data == "ping":
                await websocket.send_text("pong")
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as e:
        logger.debug(f"WebSocket session closed: {e}")
        ws_manager.disconnect(websocket)
