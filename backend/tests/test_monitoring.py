import threading
from types import SimpleNamespace
import time

import pandas as pd
import pytest
from starlette.websockets import WebSocketDisconnect
from app.services.flow_aggregator import FlowAggregator
from app.models.analysis import AnalysisJob
from app.services.endpoint_snapshot_collector import (
    EndpointApiError,
    EndpointRecord,
    EndpointSnapshotCollector,
    EndpointTableData,
)
from app.services.monitoring_adapter import (
    LiveMonitoringService,
    ScapyLiveTrafficAdapter,
    StorageNotFoundError,
)


class PacketFixture:
    def __init__(self):
        self.time = time.time()
        self.layers = {
            "IP": SimpleNamespace(src="192.0.2.10", dst="198.51.100.20"),
            "TCP": SimpleNamespace(sport=43210, dport=443, flags="A"),
        }

    def haslayer(self, layer):
        return layer in self.layers

    def getlayer(self, layer):
        return self.layers[layer]

    def __len__(self):
        return 64


def test_monitoring_status_and_prerequisites(client):
    response = client.get("/api/monitoring/status")
    assert response.status_code == 200
    data = response.json()
    assert "status" in data
    assert "mode" in data
    assert "prerequisites" in data
    assert "has_pcap" in data["prerequisites"]
    assert "is_admin" in data["prerequisites"]
    assert data["prerequisites"]["payload_free_capture"] is False
    assert data["prerequisites"]["ready_for_live"] is False
    assert data["source_type"] in {"offline", "local_packet_capture", "simulation"}
    assert "detector_health" in data
    assert "capture_health" in data


def test_monitoring_interfaces_endpoint(client):
    response = client.get("/api/monitoring/interfaces")
    assert response.status_code == 200
    data = response.json()
    assert "interfaces" in data
    assert isinstance(data["interfaces"], list)
    assert "prerequisites" in data


class EndpointSnapshotApiFixture:
    def __init__(self):
        self.fail_tcp_ipv4 = False

    def get_tcp_table(self, address_family):
        if address_family == 4 and self.fail_tcp_ipv4:
            raise EndpointApiError("GetExtendedTcpTable", 5)
        if address_family == 4:
            return EndpointTableData(
                (
                    EndpointRecord(
                        protocol="TCP",
                        address_family=4,
                        process_id=4321,
                        local_address="192.0.2.10",
                        local_port=50123,
                        remote_address="198.51.100.20",
                        remote_port=443,
                        tcp_state=5,
                    ),
                )
            )
        return EndpointTableData(())

    def get_udp_table(self, address_family):
        return EndpointTableData(())


def test_endpoint_snapshot_api_returns_complete_bounded_metadata(client, monkeypatch):
    from app.api import monitoring

    collector = EndpointSnapshotCollector(
        EndpointSnapshotApiFixture(),
        platform_name="win32",
        max_entries_per_table=1000,
        min_poll_interval_sec=0,
    )
    monkeypatch.setattr(monitoring, "get_endpoint_snapshot_collector", lambda: collector)

    response = client.post("/api/monitoring/endpoint-snapshot")

    assert response.status_code == 200
    data = response.json()
    assert data["source_type"] == "endpoint_snapshot"
    assert data["status"] == "complete"
    assert data["supported"] is True
    assert data["complete"] is True
    assert data["collection_duration_ms"] >= 0
    assert len(data["tcp_endpoints"]) == 1
    assert data["tcp_endpoints"][0]["remote_port"] == 443
    assert data["tcp_endpoints"][0]["process_id"] == 4321
    assert data["table_status"]["tcp_ipv4"] == "complete"
    assert data["udp_endpoints"] == []


def test_endpoint_snapshot_api_marks_partial_data_and_permission_failure(
    client, monkeypatch
):
    from app.api import monitoring

    fake_api = EndpointSnapshotApiFixture()
    fake_api.fail_tcp_ipv4 = True
    collector = EndpointSnapshotCollector(
        fake_api,
        platform_name="win32",
        min_poll_interval_sec=0,
    )
    monkeypatch.setattr(monitoring, "get_endpoint_snapshot_collector", lambda: collector)

    response = client.post("/api/monitoring/endpoint-snapshot")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "partial"
    assert data["complete"] is False
    assert data["table_status"]["tcp_ipv4"] == "unavailable"
    assert data["diagnostics"]["table_errors"]["tcp_ipv4"] == "permission_denied"
    assert data["tcp_endpoints"] == []
    assert "partial" in data["diagnostics"]["reason"]


def test_endpoint_snapshot_api_marks_unsupported(client, monkeypatch):
    from app.api import monitoring

    collector = EndpointSnapshotCollector(platform_name="linux")
    monkeypatch.setattr(monitoring, "get_endpoint_snapshot_collector", lambda: collector)

    unsupported = client.post("/api/monitoring/endpoint-snapshot")
    assert unsupported.status_code == 200
    assert unsupported.json()["status"] == "unsupported"
    assert unsupported.json()["supported"] is False
    assert unsupported.json()["tcp_endpoints"] == []


def test_endpoint_snapshot_api_requires_authentication(unauthenticated_client):
    unauthenticated = unauthenticated_client.post(
        "/api/monitoring/endpoint-snapshot"
    )
    assert unauthenticated.status_code == 401


def test_endpoint_snapshot_api_enforces_collector_poll_interval(client, monkeypatch):
    from app.api import monitoring

    collector = EndpointSnapshotCollector(
        EndpointSnapshotApiFixture(),
        platform_name="win32",
        min_poll_interval_sec=60,
    )
    collector.poll_once()
    monkeypatch.setattr(monitoring, "get_endpoint_snapshot_collector", lambda: collector)

    response = client.post("/api/monitoring/endpoint-snapshot")

    assert response.status_code == 429
    assert response.json()["detail"] == (
        "Please wait before requesting another endpoint snapshot."
    )


def test_windows_interface_telemetry_api_lists_starts_reads_and_stops(
    client, monkeypatch
):
    from app.api import monitoring
    from app.services.windows_interface_telemetry import (
        COUNTER_FIELDS,
        InterfaceCounterRecord,
        InterfaceCounterTable,
        InterfaceCounterValues,
    )
    from app.services.windows_interface_telemetry_session import (
        WindowsInterfaceTelemetrySession,
    )

    counters = {field: 0 for field in COUNTER_FIELDS}
    record = InterfaceCounterRecord(
        interface_guid="00112233-4455-6677-8899-aabbccddeeff",
        interface_index=7,
        alias="Lab Ethernet",
        oper_status=1,
        counters=InterfaceCounterValues(**counters),
    )

    class CounterApi:
        def get_interface_counters(self):
            return InterfaceCounterTable((record,))

    session = WindowsInterfaceTelemetrySession(
        api_factory=CounterApi,
        platform_name="win32",
    )
    monkeypatch.setattr(monitoring, "get_interface_telemetry_session", lambda: session)
    try:
        interfaces = client.get(
            "/api/monitoring/windows-interface-telemetry/interfaces"
        )
        assert interfaces.status_code == 200
        data = interfaces.json()
        assert data["status"] == "available"
        assert data["interfaces"][0]["label"] == "Lab Ethernet"
        assert data["interfaces"][0]["selectable"] is True
        assert "interface_guid" not in data["interfaces"][0]
        assert "mac" not in data["interfaces"][0]
        assert "ip" not in data["interfaces"][0]

        started = client.post(
            "/api/monitoring/windows-interface-telemetry/start",
            json={"interface_id": data["interfaces"][0]["interface_id"]},
        )
        assert started.status_code == 200
        assert started.json()["session_active"] is True

        duplicate = client.post(
            "/api/monitoring/windows-interface-telemetry/start",
            json={"interface_id": data["interfaces"][0]["interface_id"]},
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["detail"] == (
            "A Windows interface telemetry session is already active."
        )

        deadline = time.monotonic() + 2
        latest = None
        while time.monotonic() < deadline:
            latest = client.get(
                "/api/monitoring/windows-interface-telemetry/latest"
            )
            if latest.json()["poll_count"] >= 1:
                break
            time.sleep(0.01)
        assert latest is not None
        assert latest.status_code == 200
        assert latest.json()["latest_measurement"]["measurement_status"] == "baseline"
        assert latest.json()["latest_measurement"]["incoming_bytes_per_second"] is None

        stopped = client.post(
            "/api/monitoring/windows-interface-telemetry/stop"
        )
        assert stopped.status_code == 200
        assert stopped.json()["session_state"] == "stopped"
        assert stopped.json()["session_active"] is False
    finally:
        session.shutdown()


def test_windows_interface_telemetry_api_reports_unsupported_os(client, monkeypatch):
    from app.api import monitoring
    from app.services.windows_interface_telemetry_session import (
        WindowsInterfaceTelemetrySession,
    )

    session = WindowsInterfaceTelemetrySession(platform_name="linux")
    monkeypatch.setattr(monitoring, "get_interface_telemetry_session", lambda: session)

    interfaces = client.get("/api/monitoring/windows-interface-telemetry/interfaces")
    latest = client.get("/api/monitoring/windows-interface-telemetry/latest")

    assert interfaces.status_code == 200
    assert interfaces.json()["status"] == "unsupported"
    assert interfaces.json()["interfaces"] == []
    assert latest.status_code == 200
    assert latest.json()["session_state"] == "unsupported"
    assert latest.json()["session_active"] is False


def test_simulation_start_telemetry_and_stop(client):
    # Start simulation with benign scenario at 10 flows/sec
    start_resp = client.post(
        "/api/monitoring/start-simulation",
        json={"scenario": "benign", "speed": 10.0},
    )
    assert start_resp.status_code == 200
    start_data = start_resp.json()
    assert start_data["status"]["mode"] == "simulated"
    assert start_data["status"]["status"] == "RUNNING"
    assert start_data["status"]["source_type"] == "simulation"

    # Wait briefly for worker to process a few flows
    time.sleep(0.6)

    # Check telemetry
    telem_resp = client.get("/api/monitoring/telemetry")
    assert telem_resp.status_code == 200
    telem_data = telem_resp.json()
    assert telem_data["status"] == "RUNNING"
    assert telem_data["total_packets"] > 0
    assert "recent_flows" in telem_data
    assert telem_data["source_type"] == "simulation"

    # Stop simulation
    stop_resp = client.post("/api/monitoring/stop")
    assert stop_resp.status_code == 200
    stop_data = stop_resp.json()
    assert stop_data["status"]["status"] == "DISCONNECTED"
    assert stop_data["status"]["is_enabled"] is False


def test_live_monitoring_prerequisite_rejection(client):
    # Check if host is not ready for live sniffing, attempting start-live should return 400
    prereqs = ScapyLiveTrafficAdapter.check_prerequisites()
    if not prereqs["ready_for_live"]:
        resp = client.post(
            "/api/monitoring/start-live",
            json={"interface": "Ethernet"},
        )
        assert resp.status_code == 400
        assert any(
            reason in resp.json()["detail"]
            for reason in (
                "Live capture is disabled",
                "Live capture is unavailable",
                "Npcap",
                "Administrator",
            )
        )


def test_capture_queue_is_bounded_and_reports_saturation():
    adapter = ScapyLiveTrafficAdapter(
        aggregator=FlowAggregator(),
        interface="test-interface",
        queue_capacity=1,
    )
    adapter._is_running = True

    assert adapter.enqueue_packet(PacketFixture())
    assert not adapter.enqueue_packet(PacketFixture())
    metrics = adapter.get_metrics()

    assert metrics["queue_size"] == 1
    assert metrics["queue_capacity"] == 1
    assert metrics["packets_captured"] == 2
    assert metrics["packets_dropped"] == 1
    assert metrics["last_capture_at"] is not None
    assert len(adapter.drain_packets()) == 1
    assert adapter.stop()


def test_capture_adapter_stops_worker_without_hanging():
    adapter = ScapyLiveTrafficAdapter(FlowAggregator(), "test-interface")
    adapter._is_running = True
    adapter._thread = threading.Thread(
        target=adapter._stop_event.wait,
        daemon=True,
    )
    adapter._thread.start()

    assert adapter.stop()
    assert not adapter.is_active()
    assert not adapter._thread.is_alive()


def test_missing_model_artifact_is_reported_as_unavailable(monkeypatch):
    from app.services import monitoring_adapter

    def missing_artifact(_location):
        raise StorageNotFoundError("not found")

    monkeypatch.setattr(monitoring_adapter.storage, "open_binary", missing_artifact)
    service = LiveMonitoringService()
    service._load_model_artifact(SimpleNamespace(artifact_path="models/missing.joblib"))

    assert service.detector_health["status"] == "unavailable"
    assert service.detector_health["artifact_loaded"] is False
    assert service._classifier is None


def test_inference_exception_is_not_reported_as_benign():
    class FailingPreprocessor:
        def transform(self, _flow_batch):
            raise RuntimeError("model unavailable")

    service = LiveMonitoringService()
    service._classifier = object()
    service._preprocessor = FailingPreprocessor()
    service.detector_health = {
        "status": "ready",
        "artifact_loaded": True,
        "model_backed": True,
        "reason": None,
    }

    result = service._predict_flows(pd.DataFrame([{"Source Port": 443}]))

    assert result == [
        {
            "prediction_status": "inference_error",
            "predicted_label": None,
            "anomaly_score": None,
            "is_anomaly": None,
            "risk_level": "UNKNOWN",
        }
    ]
    assert service.detector_health["status"] == "error"
    assert service.detector_health["model_backed"] is False


def test_status_distinguishes_offline_simulation_and_local_capture():
    service = LiveMonitoringService()
    offline_status = service.get_status()
    assert offline_status["source_type"] == "offline"
    assert offline_status["capture_health"]["status"] == "offline"
    assert offline_status["detector_health"]["status"] == "unavailable"
    assert offline_status["detector_health"]["model_backed"] is False

    service.mode = "simulated"
    service.status = "RUNNING"
    assert service.get_status()["source_type"] == "simulation"
    assert service.get_status()["capture_health"]["status"] == "not_applicable"

    adapter = ScapyLiveTrafficAdapter(FlowAggregator(), "test-interface")
    adapter._is_running = True
    service.mode = "live"
    service.interface = "test-interface"
    service.adapter = adapter
    status = service.get_status()

    assert status["source_type"] == "local_packet_capture"
    assert status["capture_health"]["status"] == "capturing"
    assert status["capture_health"]["interface"] == "test-interface"
    assert status["capture_health"]["last_capture_at"] is None
    assert adapter.stop()


def test_unavailable_live_capture_is_rejected_before_session_creation(
    client, db_session, monkeypatch
):
    existing_jobs = db_session.query(AnalysisJob).count()
    monkeypatch.setattr(
        ScapyLiveTrafficAdapter,
        "check_prerequisites",
        staticmethod(
            lambda: {
                "ready_for_live": False,
                "pcap_instructions": (
                    "A verified payload-free capture provider is required."
                ),
            }
        ),
    )
    response = client.post(
        "/api/monitoring/start-live",
        json={"interface": "test-interface"},
    )

    assert response.status_code == 400
    assert "payload-free capture provider" in response.json()["detail"]
    assert db_session.query(AnalysisJob).count() == existing_jobs


def test_monitoring_websocket_initial_state_and_ping(client, auth_token):
    with client.websocket_connect(
        "/api/monitoring/ws",
        subprotocols=["netsentinel-auth", auth_token],
    ) as websocket:
        initial = websocket.receive_json()
        assert initial["type"] == "INITIAL_STATE"
        websocket.send_text("ping")
        assert websocket.receive_text() == "pong"


def test_monitoring_websocket_rejects_unconfigured_origin(client):
    with pytest.raises(WebSocketDisconnect) as disconnect:
        with client.websocket_connect(
            "/api/monitoring/ws",
            headers={"origin": "https://unapproved.example"},
        ):
            pass
    assert disconnect.value.code == 1008
