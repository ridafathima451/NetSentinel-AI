import asyncio
from collections import deque
import ctypes
from datetime import datetime, timezone
import logging
import os
import platform
from pathlib import Path
import queue
import random
import threading
import time
from typing import Any, Callable
import uuid

import pandas as pd

from app.core.config import settings
from app.db.session import SessionLocal
from app.ml.correlation import CorrelationEngine
from app.ml.preprocessor import BENIGN_LABELS
from app.ml.trainer import ModelTrainer
from app.models.alert import Alert
from app.models.analysis import AnalysisJob
from app.models.dataset import Dataset
from app.models.investigation import Investigation, InvestigationNote
from app.models.model_record import TrainedModel
from app.services.flow_aggregator import FlowAggregator, PacketMetadata
from app.services.storage import (
    StorageError,
    StorageNotFoundError,
    StoragePathError,
    storage,
)

logger = logging.getLogger("netsentinel.monitoring")

LIVE_FLOW_FEATURES = {
    "Source Port",
    "Destination Port",
    "Protocol",
    "Flow Duration",
    "Total Fwd Packets",
    "Total Backward Packets",
    "Flow Bytes/s",
    "Flow Packets/s",
    "Packet Length Mean",
    "Packet Length Std",
    "SYN Flag Count",
    "ACK Flag Count",
}


class MonitoringSetupError(RuntimeError):
    """Safe, user-actionable monitoring initialization failure."""


class BaseLiveTrafficAdapter:
    """Base interface for all real-time network traffic sources."""

    def start(self) -> bool:
        raise NotImplementedError

    def stop(self) -> bool:
        raise NotImplementedError

    def is_active(self) -> bool:
        raise NotImplementedError

    def get_metrics(self) -> dict[str, Any]:
        return {}


class SimulatedLiveTrafficAdapter(BaseLiveTrafficAdapter):
    """
    High-fidelity simulated live network traffic adapter.
    Generates synthetic packet streams for benign, port scanning, and brute force traffic,
    feeding them into the FlowAggregator. Requires zero kernel drivers and zero special privileges.
    """

    def __init__(
        self,
        aggregator: FlowAggregator,
        scenario: str = "mixed",
        speed: float = 5.0,  # flows per second
    ):
        self.aggregator = aggregator
        self.scenario = scenario
        self.speed = max(1.0, min(float(speed), 50.0))
        self._is_running = False
        self._thread: threading.Thread | None = None
        self.packets_generated = 0
        self.bytes_generated = 0

        # Scenario host definitions
        self.internal_server = "192.168.1.50"
        self.gateway = "192.168.1.1"
        self.benign_clients = [f"192.168.1.{i}" for i in range(10, 25)]
        self.external_dns = ["8.8.8.8", "1.1.1.1"]
        self.scanner_ip = "192.168.1.189"
        self.attacker_ip = "10.0.0.99"

        self.scan_ports = [21, 22, 23, 25, 80, 110, 139, 443, 445, 1433, 3306, 3389, 8080]
        self._scan_port_idx = 0

    def start(self) -> bool:
        if self._is_running:
            return True
        self._is_running = True
        self._thread = threading.Thread(target=self._generator_loop, daemon=True, name="SimulatedTrafficThread")
        self._thread.start()
        logger.info(f"Simulated traffic adapter started. Scenario: {self.scenario}, Speed: {self.speed} flows/s")
        return True

    def stop(self) -> bool:
        self._is_running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        logger.info("Simulated traffic adapter stopped.")
        return True

    def is_active(self) -> bool:
        return self._is_running

    def get_metrics(self) -> dict[str, Any]:
        return {
            "packets_generated": self.packets_generated,
            "bytes_generated": self.bytes_generated,
            "scenario": self.scenario,
            "speed": self.speed,
        }

    def _generator_loop(self):
        while self._is_running:
            # Determine which type of flow to generate based on scenario
            flow_type = self._pick_flow_type()
            if flow_type == "port_scan":
                self._generate_port_scan_flow()
            elif flow_type == "ssh_bruteforce":
                self._generate_ssh_bruteforce_flow()
            else:
                self._generate_benign_flow()

            # Throttle according to speed (flows per second)
            delay = 1.0 / self.speed
            time.sleep(delay)

    def _pick_flow_type(self) -> str:
        if self.scenario == "port_scan":
            return "port_scan"
        elif self.scenario == "ssh_bruteforce":
            return "ssh_bruteforce"
        elif self.scenario == "benign":
            return "benign"
        else:  # "mixed"
            r = random.random()
            if r < 0.65:
                return "benign"
            elif r < 0.85:
                return "port_scan"
            else:
                return "ssh_bruteforce"

    def _generate_benign_flow(self):
        """Generates realistic HTTP/HTTPS/DNS conversation."""
        src_ip = random.choice(self.benign_clients)
        is_dns = random.random() < 0.25
        now = time.time()

        if is_dns:
            dst_ip = random.choice(self.external_dns)
            dst_port = 53
            proto = "UDP"
            query_len = random.randint(45, 90)
            resp_len = random.randint(80, 220)

            self.aggregator.add_packet_dict(
                src_ip=src_ip,
                dst_ip=dst_ip,
                src_port=random.randint(49152, 65535),
                dst_port=dst_port,
                protocol=proto,
                packet_len=query_len,
                timestamp=now,
            )
            self.aggregator.add_packet_dict(
                src_ip=dst_ip,
                dst_ip=src_ip,
                src_port=dst_port,
                dst_port=random.randint(49152, 65535),
                protocol=proto,
                packet_len=resp_len,
                timestamp=now + 0.02,
                is_fin=True,  # close UDP conversation
            )
            self.packets_generated += 2
            self.bytes_generated += query_len + resp_len
        else:
            dst_ip = self.internal_server if random.random() < 0.6 else "142.250.190.46"
            dst_port = 443 if random.random() < 0.7 else 80
            src_port = random.randint(49152, 65535)
            proto = "TCP"

            # TCP Handshake
            self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, proto, 66, now, is_syn=True)
            self.aggregator.add_packet_dict(dst_ip, src_ip, dst_port, src_port, proto, 66, now + 0.005, is_syn=True, is_ack=True)
            self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, proto, 54, now + 0.01, is_ack=True)

            # Data transfer
            num_data = random.randint(3, 8)
            total_bytes = 186
            for i in range(num_data):
                pkt_sz = random.randint(150, 1420)
                total_bytes += pkt_sz
                if i % 2 == 0:
                    self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, proto, pkt_sz, now + 0.02 + (i * 0.01), is_ack=True)
                else:
                    self.aggregator.add_packet_dict(dst_ip, src_ip, dst_port, src_port, proto, pkt_sz, now + 0.02 + (i * 0.01), is_ack=True)

            # Teardown
            self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, proto, 54, now + 0.15, is_fin=True, is_ack=True)
            self.packets_generated += 3 + num_data + 1
            self.bytes_generated += total_bytes + 54

    def _generate_port_scan_flow(self):
        """Generates rapid SYN probe to sequential or common ports."""
        src_ip = self.scanner_ip
        dst_ip = self.internal_server
        target_port = self.scan_ports[self._scan_port_idx % len(self.scan_ports)]
        self._scan_port_idx += 1
        src_port = random.randint(40000, 60000)
        now = time.time()

        # Attacker sends solitary SYN packet
        self.aggregator.add_packet_dict(
            src_ip=src_ip,
            dst_ip=dst_ip,
            src_port=src_port,
            dst_port=target_port,
            protocol="TCP",
            packet_len=60,
            timestamp=now,
            is_syn=True,
            is_ack=False,
        )

        # Target sends RST/ACK rejection (closed port) or SYN-ACK
        if target_port in [80, 443]:
            # Open port response
            self.aggregator.add_packet_dict(
                src_ip=dst_ip,
                dst_ip=src_ip,
                src_port=target_port,
                dst_port=src_port,
                protocol="TCP",
                packet_len=60,
                timestamp=now + 0.001,
                is_syn=True,
                is_ack=True,
            )
            # Scanner aborts with RST
            self.aggregator.add_packet_dict(
                src_ip=src_ip,
                dst_ip=dst_ip,
                src_port=src_port,
                dst_port=target_port,
                protocol="TCP",
                packet_len=54,
                timestamp=now + 0.002,
                is_rst=True,
            )
            self.packets_generated += 3
            self.bytes_generated += 174
        else:
            # Closed port reset
            self.aggregator.add_packet_dict(
                src_ip=dst_ip,
                dst_ip=src_ip,
                src_port=target_port,
                dst_port=src_port,
                protocol="TCP",
                packet_len=54,
                timestamp=now + 0.001,
                is_rst=True,
                is_ack=True,
            )
            self.packets_generated += 2
            self.bytes_generated += 114

    def _generate_ssh_bruteforce_flow(self):
        """Generates repeated SSH authentication attempts."""
        src_ip = self.attacker_ip
        dst_ip = self.internal_server
        dst_port = 22
        src_port = random.randint(35000, 62000)
        now = time.time()

        # Handshake
        self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, "TCP", 66, now, is_syn=True)
        self.aggregator.add_packet_dict(dst_ip, src_ip, dst_port, src_port, "TCP", 66, now + 0.005, is_syn=True, is_ack=True)
        self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, "TCP", 54, now + 0.01, is_ack=True)

        # SSH key exchange & banner
        self.aggregator.add_packet_dict(dst_ip, src_ip, dst_port, src_port, "TCP", 450, now + 0.02, is_ack=True)
        self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, "TCP", 380, now + 0.04, is_ack=True)

        # Authentication payload attempt
        self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, "TCP", 120, now + 0.08, is_ack=True)
        # Auth failure from server
        self.aggregator.add_packet_dict(dst_ip, src_ip, dst_port, src_port, "TCP", 88, now + 0.12, is_ack=True)

        # Connection reset/teardown
        self.aggregator.add_packet_dict(src_ip, dst_ip, src_port, dst_port, "TCP", 54, now + 0.15, is_fin=True)

        self.packets_generated += 7
        self.bytes_generated += 1212


class ScapyLiveTrafficAdapter(BaseLiveTrafficAdapter):
    """
    Scapy packet adapter. Live start is gated until the socket can guarantee
    header-only capture instead of receiving full packet payloads.
    """

    PAYLOAD_FREE_CAPTURE_SUPPORTED = False

    def __init__(
        self,
        aggregator: FlowAggregator,
        interface: str,
        queue_capacity: int = 2048,
    ):
        if queue_capacity < 1:
            raise ValueError("Capture queue capacity must be positive.")
        self.aggregator = aggregator
        self.interface = interface
        self._is_running = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._packet_queue: queue.Queue[PacketMetadata] = queue.Queue(maxsize=queue_capacity)
        self._stats_lock = threading.Lock()
        self.packets_captured = 0
        self.bytes_captured = 0
        self.packets_dropped = 0
        self.packets_ignored = 0
        self.last_capture_at: str | None = None
        self.last_error: str | None = None

    @staticmethod
    def check_prerequisites() -> dict[str, Any]:
        """Checks capture support and reports privilege state without requesting elevation."""
        os_name = platform.system()
        is_admin = False
        if os_name == "Windows":
            try:
                is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
            except Exception:
                is_admin = False
        elif hasattr(os, "geteuid"):
            is_admin = os.geteuid() == 0

        use_pcap = False
        try:
            import scapy.config
            use_pcap = bool(getattr(scapy.config.conf, "use_pcap", False))
        except Exception:
            use_pcap = False

        payload_free_capture = ScapyLiveTrafficAdapter.PAYLOAD_FREE_CAPTURE_SUPPORTED
        ready_for_live = (
            settings.ALLOW_LIVE_CAPTURE
            and use_pcap
            and payload_free_capture
        )
        if not settings.ALLOW_LIVE_CAPTURE:
            pcap_instructions = (
                "Live capture is disabled on this server. Use simulated monitoring or a separately configured local capture agent."
            )
        elif not use_pcap:
            pcap_instructions = (
                "Npcap/libpcap support is unavailable. Install and configure a capture provider manually; no setup is performed by NetSentinel."
            )
        elif not payload_free_capture:
            pcap_instructions = (
                "Live capture is disabled because the current Scapy socket receives full packets before metadata parsing. "
                "A verified header-only capture provider is required to avoid capturing payloads."
            )
        else:
            pcap_instructions = (
                "A payload-free capture provider is available. The operating system may still deny access; "
                "NetSentinel will not request elevation."
            )

        return {
            "is_admin": is_admin,
            "has_pcap": use_pcap,
            "payload_free_capture": payload_free_capture,
            "ready_for_live": ready_for_live,
            "capture_enabled": settings.ALLOW_LIVE_CAPTURE,
            "os": os_name,
            "pcap_instructions": pcap_instructions,
        }

    @staticmethod
    def get_interfaces() -> list[dict[str, Any]]:
        """Returns detected network interfaces on the host."""
        results = []
        try:
            from scapy.arch.windows import get_windows_if_list
            ifs = get_windows_if_list()
            for item in ifs:
                name = item.get("name", "Unknown")
                desc = item.get("description", "")
                ips = item.get("ips", [])
                mac = item.get("mac", "")
                guid = item.get("guid", "")
                # Format friendly display
                ip_str = ", ".join([ip for ip in ips if ":" not in ip])  # IPv4 prefer
                results.append({
                    "id": name,
                    "name": name,
                    "description": desc,
                    "ip": ip_str or (ips[0] if ips else "No IP"),
                    "mac": mac,
                    "guid": guid,
                })
        except Exception as e:
            logger.warning(f"Failed to query Windows interfaces via Scapy: {e}")
            try:
                import scapy.all as scapy
                for iface_name in scapy.get_if_list():
                    results.append({
                        "id": iface_name,
                        "name": iface_name,
                        "description": iface_name,
                        "ip": "Unknown",
                        "mac": "",
                        "guid": "",
                    })
            except Exception:
                pass

        return results

    def start(self) -> bool:
        if self._is_running:
            return True

        prereqs = self.check_prerequisites()
        if not prereqs["ready_for_live"]:
            self._set_last_error(prereqs["pcap_instructions"])
            raise RuntimeError(prereqs["pcap_instructions"])

        self._stop_event.clear()
        self._is_running = True
        self._set_last_error(None)
        self._thread = threading.Thread(target=self._sniff_loop, daemon=True, name="ScapySnifferThread")
        self._thread.start()
        logger.info(f"Scapy live capture adapter started on interface '{self.interface}'")
        return True

    def stop(self) -> bool:
        self._is_running = False
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        if self._thread and self._thread.is_alive():
            self._set_last_error("Capture thread did not stop within the shutdown timeout.")
            return False
        logger.info("Scapy live capture adapter stopped.")
        return True

    def is_active(self) -> bool:
        return self._is_running

    def get_metrics(self) -> dict[str, Any]:
        with self._stats_lock:
            return {
                "packets_captured": self.packets_captured,
                "bytes_captured": self.bytes_captured,
                "packets_dropped": self.packets_dropped,
                "packets_ignored": self.packets_ignored,
                "last_capture_at": self.last_capture_at,
                "queue_size": self._packet_queue.qsize(),
                "queue_capacity": self._packet_queue.maxsize,
                "interface": self.interface,
                "last_error": self.last_error,
            }

    def _set_last_error(self, message: str | None) -> None:
        with self._stats_lock:
            self.last_error = message

    def enqueue_packet(self, packet: Any) -> bool:
        """Extracts metadata and enqueues it without retaining the Scapy packet."""
        if not self._is_running:
            return False
        metadata = self.aggregator.parse_scapy_packet(packet)
        if metadata is None:
            with self._stats_lock:
                self.packets_ignored += 1
            return False

        with self._stats_lock:
            self.packets_captured += 1
            self.bytes_captured += metadata.packet_len
            self.last_capture_at = datetime.fromtimestamp(
                metadata.timestamp,
                timezone.utc,
            ).isoformat()

        try:
            self._packet_queue.put_nowait(metadata)
            return True
        except queue.Full:
            with self._stats_lock:
                self.packets_dropped += 1
            return False

    def drain_packets(self, limit: int = 256) -> list[PacketMetadata]:
        if limit < 1:
            return []
        packets = []
        for _ in range(limit):
            try:
                packets.append(self._packet_queue.get_nowait())
                self._packet_queue.task_done()
            except queue.Empty:
                break
        return packets

    def _sniff_loop(self):
        try:
            import scapy.all as scapy

            def packet_handler(pkt):
                self.enqueue_packet(pkt)

            while self._is_running and not self._stop_event.is_set():
                scapy.sniff(
                    iface=self.interface,
                    prn=packet_handler,
                    store=False,
                    timeout=0.25,
                    stop_filter=lambda p: self._stop_event.is_set(),
                )
        except Exception as e:
            self._set_last_error(f"Packet capture failed ({type(e).__name__}).")
            logger.error("Scapy sniffing terminated (%s)", type(e).__name__)
            self._is_running = False


class LiveMonitoringService:
    """
    Unified Real-Time Monitoring Orchestrator.
    Manages active adapters (Simulation or Live Capture), flushes flow records,
    executes machine learning evaluation (Isolation Forest + Random Forest),
    generates explainability insights, updates telemetry, and applies deduplication.
    """

    def __init__(self):
        self.aggregator = FlowAggregator(idle_timeout_sec=1.5, active_timeout_sec=4.0)
        self.adapter: BaseLiveTrafficAdapter | None = None
        self.mode: str = "idle"  # "idle", "simulated", "live"
        self.status: str = "DISCONNECTED"  # "DISCONNECTED", "RUNNING", "ERROR"
        self.scenario: str = "mixed"
        self.interface: str = ""
        self.speed: float = 5.0
        self.start_time: float | None = None

        # Statistics
        self.total_packets = 0
        self.total_flows = 0
        self.total_anomalies = 0
        self.total_alerts = 0
        self.total_bytes = 0
        self.bandwidth_kbps = 0.0

        # Memory circular buffers for live UI feeds
        self.recent_flows: deque[dict[str, Any]] = deque(maxlen=50)
        self.recent_alerts: deque[dict[str, Any]] = deque(maxlen=30)

        # Alert deduplication cache: (src_ip, dst_ip, label) -> last_alert_time
        self._alert_dedup_cache: dict[tuple, float] = {}

        # ML Resources
        self.active_model_id: str | None = None
        self.active_model_name = "No compatible model loaded"
        self._classifier = None
        self._preprocessor = None
        self._model_features: list[str] = []
        self._benign_label: Any = None
        self.detector_health: dict[str, Any] = {
            "status": "unavailable",
            "artifact_loaded": False,
            "model_backed": False,
            "reason": "No compatible active model artifact is loaded.",
        }
        self.last_capture_at: str | None = None

        # Session tracking
        self.session_job_id: str | None = None
        self.session_dataset_id: str = "live-monitoring-stream"

        # Background processing
        self._is_engine_running = False
        self._engine_thread: threading.Thread | None = None
        self._broadcast_callback: Callable[[dict[str, Any]], Any] | None = None

    def set_broadcast_callback(self, callback: Callable[[dict[str, Any]], Any]):
        """Sets callback function for pushing WebSocket events to connected frontend clients."""
        self._broadcast_callback = callback

    def get_status(self) -> dict[str, Any]:
        elapsed = round(time.time() - self.start_time, 1) if (self.start_time and self.status == "RUNNING") else 0.0
        total_pkts = self.total_packets
        total_byts = self.total_bytes
        if self.adapter:
            m = self.adapter.get_metrics()
            total_pkts = max(total_pkts, m.get("packets_generated", 0) + m.get("packets_captured", 0))
            total_byts = max(total_byts, m.get("bytes_generated", 0) + m.get("bytes_captured", 0))

        source_type = "offline"
        capture_health: dict[str, Any] = {
            "status": "offline",
            "last_capture_at": self.last_capture_at,
            "packets_captured": 0,
            "bytes_captured": 0,
            "packets_dropped": 0,
            "packets_ignored": 0,
            "queue_size": 0,
            "queue_capacity": 0,
            "interface": None,
            "reason": None,
        }
        if self.status != "DISCONNECTED" and self.mode == "live":
            source_type = "local_packet_capture"
            capture_health["status"] = "starting"
            capture_health["interface"] = self.interface or None
            if isinstance(self.adapter, ScapyLiveTrafficAdapter):
                metrics = self.adapter.get_metrics()
                self.last_capture_at = metrics["last_capture_at"] or self.last_capture_at
                capture_health.update(
                    status=(
                        "error"
                        if metrics["last_error"]
                        else "capturing"
                        if self.adapter.is_active()
                        else "stopped"
                    ),
                    last_capture_at=self.last_capture_at,
                    packets_captured=metrics["packets_captured"],
                    bytes_captured=metrics["bytes_captured"],
                    packets_dropped=metrics["packets_dropped"],
                    packets_ignored=metrics["packets_ignored"],
                    queue_size=metrics["queue_size"],
                    queue_capacity=metrics["queue_capacity"],
                    interface=metrics["interface"],
                    reason=metrics["last_error"],
                )
        elif self.status != "DISCONNECTED" and self.mode == "simulated":
            source_type = "simulation"
            capture_health["status"] = "not_applicable"

        return {
            "status": self.status,
            "is_enabled": self.status == "RUNNING",
            "mode": self.mode,
            "source_type": source_type,
            "scenario": self.scenario,
            "interface": self.interface if source_type == "local_packet_capture" else "",
            "speed": self.speed,
            "active_flows": self.aggregator.active_flow_count,
            "total_packets": total_pkts,
            "total_flows": self.total_flows,
            "total_anomalies": self.total_anomalies,
            "total_alerts": self.total_alerts,
            "total_bytes": total_byts,
            "bandwidth_kbps": round(self.bandwidth_kbps, 2),
            "elapsed_seconds": elapsed,
            "session_job_id": self.session_job_id,
            "model_name": self.active_model_name,
            "detector_health": dict(self.detector_health),
            "capture_health": capture_health,
        }

    def get_telemetry(self) -> dict[str, Any]:
        return {
            **self.get_status(),
            "recent_flows": list(self.recent_flows),
            "recent_alerts": list(self.recent_alerts),
        }

    def start_simulation(
        self,
        scenario: str = "mixed",
        speed: float = 5.0,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        """Starts real-time simulated network traffic monitoring."""
        self.stop()
        self.mode = "simulated"
        self.interface = ""
        self.last_capture_at = None
        self.aggregator.set_source("simulation")
        self._init_session(mode="simulated", model_id=model_id)

        self.scenario = scenario
        self.speed = float(speed)

        self.adapter = SimulatedLiveTrafficAdapter(
            aggregator=self.aggregator,
            scenario=scenario,
            speed=speed,
        )
        self.adapter.start()

        self._start_engine_loop()
        self.status = "RUNNING"
        self.start_time = time.time()
        logger.info(f"LiveMonitoringService started in SIMULATION mode ({scenario}).")
        self._broadcast_status()
        return self.get_status()

    def start_live(
        self,
        interface: str,
        model_id: str | None = None,
    ) -> dict[str, Any]:
        """Starts real-time live network packet capture monitoring on a hardware interface."""
        prereqs = ScapyLiveTrafficAdapter.check_prerequisites()
        if not prereqs["ready_for_live"]:
            raise RuntimeError(prereqs["pcap_instructions"])

        self.stop()

        self.mode = "live"
        self.interface = interface
        self.last_capture_at = None
        self.aggregator.set_source("local_packet_capture", interface)
        self._init_session(mode="live", model_id=model_id)

        self.adapter = ScapyLiveTrafficAdapter(
            aggregator=self.aggregator,
            interface=interface,
        )
        self.adapter.start()

        self._start_engine_loop()
        self.status = "RUNNING"
        self.start_time = time.time()
        logger.info(f"LiveMonitoringService started in LIVE CAPTURE mode on interface '{interface}'.")
        self._broadcast_status()
        return self.get_status()

    def stop(self) -> dict[str, Any]:
        """Stops live or simulated traffic monitoring cleanly."""
        adapter = self.adapter
        if adapter and not adapter.stop():
            self.status = "ERROR"
            self._broadcast_status()
            raise RuntimeError("The capture adapter did not stop safely; it remains attached.")

        self._is_engine_running = False
        if self._engine_thread and self._engine_thread.is_alive():
            self._engine_thread.join(timeout=2.0)
        if self._engine_thread and self._engine_thread.is_alive():
            self.status = "ERROR"
            self._broadcast_status()
            raise RuntimeError("The monitoring worker did not stop safely.")

        if isinstance(adapter, ScapyLiveTrafficAdapter):
            self._process_capture_packets(adapter, limit=adapter.get_metrics()["queue_capacity"])
            self.last_capture_at = (
                adapter.get_metrics()["last_capture_at"] or self.last_capture_at
            )

        # Flush remaining flows
        remaining = self.aggregator.flush_expired(current_time=time.time() + 999.0)
        if remaining:
            self._evaluate_flow_batch(remaining)

        self.aggregator.clear()
        self.aggregator.set_source("offline")
        self.adapter = None
        self.status = "DISCONNECTED"
        self.mode = "idle"
        self.interface = ""
        self.bandwidth_kbps = 0.0

        # Close session in DB
        self._close_session()

        logger.info("LiveMonitoringService stopped.")
        self._broadcast_status()
        return self.get_status()

    def _init_session(self, mode: str, model_id: str | None = None):
        """Initializes database records, loads ML models, and sets baseline."""
        self.aggregator.clear()
        self.recent_flows.clear()
        self.recent_alerts.clear()
        self._alert_dedup_cache.clear()
        self.total_packets = 0
        self.total_flows = 0
        self.total_anomalies = 0
        self.total_alerts = 0
        self.total_bytes = 0
        self.bandwidth_kbps = 0.0

        db = SessionLocal()
        try:
            # 1. Ensure live stream Dataset record exists
            live_ds = db.query(Dataset).filter(Dataset.id == self.session_dataset_id).first()
            if not live_ds:
                live_ds = Dataset(
                    id=self.session_dataset_id,
                    filename="live_stream.pcap",
                    original_filename="Live Network Stream",
                    file_path=str(settings.DATA_DIR / "live_stream.pcap"),
                    file_size_bytes=0,
                    row_count=0,
                    column_count=12,
                    has_labels=0,
                    has_ips=1,
                    has_timestamps=1,
                )
                db.add(live_ds)
                db.commit()

            # 2. Load a compatible existing model; monitoring may remain metadata-only.
            self._load_model_record(db, model_id)

            # 3. Create AnalysisJob session
            self.session_job_id = str(uuid.uuid4())
            job = AnalysisJob(
                id=self.session_job_id,
                dataset_id=self.session_dataset_id,
                model_id=self.active_model_id,
                pipeline_type=f"Real-Time Stream ({mode.title()})",
                status="RUNNING",
                total_records=0,
                anomalies_detected=0,
                high_risk_count=0,
                medium_risk_count=0,
                low_risk_count=0,
                execution_time_seconds=0.0,
                summary_metrics={
                    "mode": mode,
                    "source_type": self.aggregator.source_type,
                    "detector_status": self.detector_health["status"],
                },
            )
            db.add(job)
            db.commit()

        except MonitoringSetupError:
            db.rollback()
            raise
        except Exception as e:
            logger.error("Error initializing live session (%s)", type(e).__name__)
            db.rollback()
            raise RuntimeError("Could not initialize the monitoring session.") from e
        finally:
            db.close()

    def _load_model_record(self, db, model_id: str | None) -> None:
        self.active_model_id = None
        self.active_model_name = "No compatible model loaded"
        self._set_detector_unavailable(
            "No compatible active classification model artifact is loaded."
        )

        query = db.query(TrainedModel).filter(
            TrainedModel.status == "ACTIVE",
            TrainedModel.task_type == "classification",
        )
        if model_id:
            query = query.filter(TrainedModel.id == model_id)
        else:
            query = query.order_by(TrainedModel.created_at.desc())
        model_record = query.first()
        if model_record is None:
            return

        self.active_model_id = str(model_record.id)
        self.active_model_name = str(model_record.name)
        self._load_model_artifact(model_record)

    def _load_model_artifact(self, model_record) -> None:
        try:
            with storage.open_binary(str(model_record.artifact_path)) as artifact:
                bundle = ModelTrainer.load_artifact(artifact)
            classifier = bundle.get("model") if isinstance(bundle, dict) else None
            preprocessor = bundle.get("preprocessor") if isinstance(bundle, dict) else None
            features = bundle.get("feature_names") if isinstance(bundle, dict) else None
            classes = getattr(classifier, "classes_", None)
            preprocessor_features = getattr(preprocessor, "feature_cols", None)
            benign_labels = {
                str(value).strip().lower() for value in BENIGN_LABELS
            }
            benign_label = next(
                (
                    label
                    for label in (classes if classes is not None else [])
                    if str(label).strip().lower() in benign_labels
                ),
                None,
            )
            if (
                not callable(getattr(classifier, "predict", None))
                or not callable(getattr(classifier, "predict_proba", None))
                or not getattr(preprocessor, "is_fitted", False)
                or not isinstance(features, list)
                or not features
                or features != preprocessor_features
                or not set(features).issubset(LIVE_FLOW_FEATURES)
                or benign_label is None
            ):
                raise ValueError("Model artifact is incompatible with live flow features.")

            expected_feature_count = getattr(classifier, "n_features_in_", len(features))
            if expected_feature_count != len(features):
                raise ValueError("Model feature count does not match its preprocessor.")
        except (StorageNotFoundError, StoragePathError, StorageError) as exc:
            logger.warning("Monitoring model artifact unavailable (%s)", type(exc).__name__)
            self._set_detector_unavailable(
                "The model artifact is missing or outside the configured model storage."
            )
            return
        except Exception as exc:
            logger.warning("Monitoring model artifact is incompatible (%s)", type(exc).__name__)
            self.detector_health = {
                "status": "error",
                "artifact_loaded": False,
                "model_backed": False,
                "reason": "The saved model artifact could not be loaded or is incompatible.",
            }
            self._classifier = None
            self._preprocessor = None
            self._model_features = []
            self._benign_label = None
            return

        self._classifier = classifier
        self._preprocessor = preprocessor
        self._model_features = features
        self._benign_label = benign_label
        self.detector_health = {
            "status": "ready",
            "artifact_loaded": True,
            "model_backed": True,
            "reason": None,
        }

    def _set_detector_unavailable(self, reason: str) -> None:
        self._classifier = None
        self._preprocessor = None
        self._model_features = []
        self._benign_label = None
        self.detector_health = {
            "status": "unavailable",
            "artifact_loaded": False,
            "model_backed": False,
            "reason": reason,
        }

    def _close_session(self):
        """Updates the AnalysisJob in the database to COMPLETED."""
        if not self.session_job_id:
            return
        job_id = self.session_job_id
        self.session_job_id = None
        try:
            db = SessionLocal()
            try:
                job = db.query(AnalysisJob).filter(AnalysisJob.id == job_id).first()
                if job:
                    job.status = "COMPLETED"
                    job.total_records = self.total_flows
                    job.anomalies_detected = self.total_anomalies
                    job.execution_time_seconds = round(time.time() - (self.start_time or time.time()), 2)
                    db.commit()
            except Exception as e:
                logger.warning(f"Error closing analysis session: {e}")
            finally:
                db.close()
        except Exception as e:
            logger.warning(f"Could not open session to close analysis: {e}")

    def _start_engine_loop(self):
        self._is_engine_running = True
        self._engine_thread = threading.Thread(target=self._engine_worker, daemon=True, name="LiveMonitoringEngine")
        self._engine_thread.start()

    def _engine_worker(self):
        """Owns flow aggregation, inference, persistence, and telemetry updates."""
        last_stat_time = time.time()
        bytes_at_last_stat = 0

        while self._is_engine_running:
            now = time.time()

            adapter = self.adapter
            if isinstance(adapter, ScapyLiveTrafficAdapter):
                self._process_capture_packets(adapter)
                capture_metrics = adapter.get_metrics()
                if capture_metrics["last_error"]:
                    self.status = "ERROR"

            # The capture thread only enqueues parsed metadata; this worker owns flow state.
            flushed = self.aggregator.flush_expired(current_time=now)
            if flushed:
                self._evaluate_flow_batch(flushed)

            # 2. Update bandwidth KB/s window every 1.0 second
            if now - last_stat_time >= 1.0:
                elapsed = now - last_stat_time
                current_bytes = self.total_bytes
                if self.adapter:
                    m = self.adapter.get_metrics()
                    current_bytes = max(current_bytes, m.get("bytes_generated", 0) + m.get("bytes_captured", 0))
                bytes_diff = max(0, current_bytes - bytes_at_last_stat)
                self.bandwidth_kbps = (bytes_diff / 1024.0) / elapsed
                last_stat_time = now
                bytes_at_last_stat = current_bytes

                # Broadcast live telemetry update
                self._broadcast_telemetry()

            time.sleep(0.3)

    def _process_capture_packets(
        self,
        adapter: ScapyLiveTrafficAdapter,
        limit: int = 256,
    ) -> None:
        completed_flows = []
        for packet in adapter.drain_packets(limit):
            completed = self.aggregator.add_packet_metadata(
                packet,
                source_type="local_packet_capture",
                interface=adapter.interface,
            )
            if completed is not None:
                completed_flows.append(completed)
        if completed_flows:
            self._evaluate_flow_batch(completed_flows)

    def _predict_flows(self, flow_batch: pd.DataFrame) -> list[dict[str, Any]]:
        count = len(flow_batch)
        unavailable = {
            "prediction_status": "model_unavailable",
            "predicted_label": None,
            "anomaly_score": None,
            "is_anomaly": None,
            "risk_level": "UNKNOWN",
        }
        if (
            self._classifier is None
            or self._preprocessor is None
            or not self.detector_health.get("artifact_loaded")
        ):
            return [dict(unavailable) for _ in range(count)]

        try:
            features = self._preprocessor.transform(flow_batch)
            predictions = list(self._classifier.predict(features))
            probabilities = self._classifier.predict_proba(features)
            classes = list(self._classifier.classes_)
            benign_index = next(
                index
                for index, label in enumerate(classes)
                if str(label).strip().lower()
                in {str(value).strip().lower() for value in BENIGN_LABELS}
            )
            if (
                len(predictions) != count
                or probabilities.shape[0] != count
                or probabilities.shape[1] != len(classes)
            ):
                raise ValueError("Model returned an invalid prediction shape.")

            results = []
            benign_labels = {
                str(value).strip().lower() for value in BENIGN_LABELS
            }
            for prediction, probabilities_row in zip(predictions, probabilities):
                label = str(prediction)
                is_anomaly = label.strip().lower() not in benign_labels
                risk = "LOW"
                if is_anomaly:
                    risk = (
                        "CRITICAL"
                        if label.strip().lower() in {"portscan", "ssh-patator", "ddos"}
                        else "HIGH"
                    )
                results.append({
                    "prediction_status": "ready",
                    "predicted_label": label,
                    "anomaly_score": max(
                        0.0,
                        min(1.0, 1.0 - float(probabilities_row[benign_index])),
                    ),
                    "is_anomaly": is_anomaly,
                    "risk_level": risk,
                })
        except Exception as exc:
            logger.warning("Monitoring inference failed (%s)", type(exc).__name__)
            self.detector_health = {
                "status": "error",
                "artifact_loaded": True,
                "model_backed": False,
                "reason": "Inference failed; detections are unavailable until the model is healthy.",
            }
            return [
                {
                    "prediction_status": "inference_error",
                    "predicted_label": None,
                    "anomaly_score": None,
                    "is_anomaly": None,
                    "risk_level": "UNKNOWN",
                }
                for _ in range(count)
            ]

        self.detector_health = {
            "status": "ready",
            "artifact_loaded": True,
            "model_backed": True,
            "reason": None,
        }
        return results

    def _evaluate_flow_batch(self, flows: list[dict[str, Any]]):
        """Scores completed flows only when a compatible model is available."""
        if not flows:
            return

        df_batch = pd.DataFrame(flows)
        count = len(df_batch)
        self.total_flows += count
        predictions = self._predict_flows(df_batch)

        for f in flows:
            self.total_packets += f.get("_total_packets", 1)
            self.total_bytes += f.get("_total_bytes", 60)

        new_alerts_to_db = []
        for flow, prediction in zip(flows, predictions):
            anomaly = prediction["is_anomaly"]
            if anomaly is True:
                self.total_anomalies += 1

            event_dict = {
                "timestamp": flow["Timestamp"],
                "src_ip": flow["Source IP"],
                "dst_ip": flow["Destination IP"],
                "src_port": flow["Source Port"],
                "dst_port": flow["Destination Port"],
                "protocol": flow["Protocol"],
                "bytes": flow["_total_bytes"],
                "packets": flow["_total_packets"],
                "duration_seconds": flow["_duration_seconds"],
                "source_type": flow["source_type"],
                "interface": flow["interface"],
                **prediction,
            }
            if event_dict["anomaly_score"] is not None:
                event_dict["anomaly_score"] = round(event_dict["anomaly_score"], 3)
            self.recent_flows.appendleft(event_dict)

            if anomaly is not True:
                continue
            pred_label = event_dict["predicted_label"]
            dedup_key = (
                event_dict["src_ip"],
                event_dict["dst_ip"],
                event_dict["dst_port"],
                pred_label,
            )
            now_ts = time.time()
            last_time = self._alert_dedup_cache.get(dedup_key, 0.0)
            if now_ts - last_time < 20.0:
                continue

            self._alert_dedup_cache[dedup_key] = now_ts
            self.total_alerts += 1
            score = float(event_dict["anomaly_score"])
            risk = event_dict["risk_level"]
            alert_id = str(uuid.uuid4())
            alert_record = Alert(
                id=alert_id,
                analysis_id=self.session_job_id,
                dataset_id=self.session_dataset_id,
                row_index=self.total_flows,
                timestamp_str=event_dict["timestamp"],
                source_ip=event_dict["src_ip"],
                destination_ip=event_dict["dst_ip"],
                source_port=event_dict["src_port"],
                destination_port=event_dict["dst_port"],
                protocol=event_dict["protocol"],
                predicted_label=pred_label,
                anomaly_score=score,
                is_anomaly=1,
                risk_level=risk,
                status="NEW",
                features_payload={
                    "Flow Bytes/s": round(flow.get("Flow Bytes/s", 0), 1),
                    "Flow Packets/s": round(flow.get("Flow Packets/s", 0), 1),
                    "Duration (s)": flow["_duration_seconds"],
                    "Total Packets": flow["_total_packets"],
                },
                top_explanations=[],
            )
            new_alerts_to_db.append(alert_record)
            ui_alert = {
                "id": alert_id,
                "timestamp": event_dict["timestamp"],
                "src_ip": event_dict["src_ip"],
                "dst_ip": event_dict["dst_ip"],
                "src_port": event_dict["src_port"],
                "dst_port": event_dict["dst_port"],
                "protocol": event_dict["protocol"],
                "label": pred_label,
                "anomaly_score": score,
                "risk_level": risk,
                "source_type": event_dict["source_type"],
                "interface": event_dict["interface"],
                "explanations": [],
            }
            self.recent_alerts.appendleft(ui_alert)
            self._broadcast_alert(ui_alert)

        if not new_alerts_to_db:
            return

        db = SessionLocal()
        try:
            db.bulk_save_objects(new_alerts_to_db)
            db.commit()

            job = db.query(AnalysisJob).filter(AnalysisJob.id == self.session_job_id).first()
            if job:
                job.total_records = self.total_flows
                job.anomalies_detected = self.total_anomalies
                job.high_risk_count = sum(
                    1 for alert in new_alerts_to_db
                    if alert.risk_level in ["CRITICAL", "HIGH"]
                )
                db.commit()

            if len(new_alerts_to_db) >= 2:
                incidents = CorrelationEngine.correlate_alerts(new_alerts_to_db[:10])
                for incident_data in incidents[:2]:
                    incident = Investigation(
                        id=str(uuid.uuid4()),
                        title=f"[Live] {incident_data['title']}",
                        summary=incident_data["summary"],
                        status="OPEN",
                        priority=incident_data["priority"],
                        correlation_reason=incident_data["correlation_reason"],
                        target_entity=incident_data["target_entity"],
                    )
                    db.add(incident)
                    db.commit()

                    note = InvestigationNote(
                        id=str(uuid.uuid4()),
                        investigation_id=incident.id,
                        author="NetSentinel Live Correlation Engine",
                        content=f"Real-time correlated incident: {incident_data['summary']}",
                        note_type="SYSTEM",
                    )
                    db.add(note)
                    db.commit()
        except Exception as exc:
            logger.error("Error persisting monitoring alerts (%s)", type(exc).__name__)
            db.rollback()
        finally:
            db.close()

    def _broadcast_status(self):
        if self._broadcast_callback:
            try:
                self._broadcast_callback({
                    "type": "MONITORING_STATUS",
                    "payload": self.get_status(),
                })
            except Exception as e:
                logger.debug(f"Broadcast error: {e}")

    def _broadcast_telemetry(self):
        if self._broadcast_callback:
            try:
                self._broadcast_callback({
                    "type": "LIVE_TELEMETRY",
                    "payload": self.get_telemetry(),
                })
            except Exception as e:
                logger.debug(f"Broadcast error: {e}")

    def _broadcast_alert(self, alert_dict: dict[str, Any]):
        if self._broadcast_callback:
            try:
                self._broadcast_callback({
                    "type": "NEW_ALERT",
                    "payload": alert_dict,
                })
            except Exception as e:
                logger.debug(f"Broadcast error: {e}")


# Singleton instance accessible throughout the application
live_monitoring_service = LiveMonitoringService()
monitoring_adapter = live_monitoring_service
