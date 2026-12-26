from dataclasses import dataclass
from datetime import datetime, timezone
import math
import threading
import time
from typing import Any


@dataclass(frozen=True)
class PacketMetadata:
    src_ip: str
    dst_ip: str
    src_port: int
    dst_port: int
    protocol: str
    packet_len: int
    timestamp: float
    is_syn: bool = False
    is_ack: bool = False
    is_fin: bool = False
    is_rst: bool = False


class FlowSession:
    """Internal state representation for an ongoing bidirectional 5-tuple flow."""

    def __init__(
        self,
        src_ip: str,
        dst_ip: str,
        src_port: int,
        dst_port: int,
        protocol: str,
        packet_len: int,
        timestamp: float,
        is_syn: bool = False,
        is_ack: bool = False,
        is_fin: bool = False,
        is_rst: bool = False,
        source_type: str = "unspecified",
        interface: str | None = None,
    ):
        self.fwd_src_ip = src_ip
        self.fwd_dst_ip = dst_ip
        self.fwd_src_port = src_port
        self.fwd_dst_port = dst_port
        self.protocol = protocol.upper()
        self.source_type = source_type
        self.interface = interface

        self.start_time = timestamp
        self.last_time = timestamp

        self.fwd_packets = 1
        self.bwd_packets = 0
        self.fwd_bytes = packet_len
        self.bwd_bytes = 0

        self.packet_length_count = 1
        self.packet_length_sum = packet_len
        self.packet_length_sum_squares = packet_len * packet_len
        self.syn_count = 1 if is_syn else 0
        self.ack_count = 1 if is_ack else 0
        self.is_closed = is_fin or is_rst

    def add_packet(
        self,
        src_ip: str,
        packet_len: int,
        timestamp: float,
        is_syn: bool = False,
        is_ack: bool = False,
        is_fin: bool = False,
        is_rst: bool = False,
    ):
        """Updates flow state depending on whether packet is forward or reverse."""
        self.last_time = max(self.last_time, timestamp)
        self.packet_length_count += 1
        self.packet_length_sum += packet_len
        self.packet_length_sum_squares += packet_len * packet_len

        if src_ip == self.fwd_src_ip:
            self.fwd_packets += 1
            self.fwd_bytes += packet_len
        else:
            self.bwd_packets += 1
            self.bwd_bytes += packet_len

        if is_syn:
            self.syn_count += 1
        if is_ack:
            self.ack_count += 1
        if is_fin or is_rst:
            self.is_closed = True

    @property
    def total_packets(self) -> int:
        return self.fwd_packets + self.bwd_packets

    @property
    def total_bytes(self) -> int:
        return self.fwd_bytes + self.bwd_bytes

    def to_feature_dict(self) -> dict[str, Any]:
        """
        Calculates and returns the exact 12 flow features expected by NetSentinel AI
        machine learning models and preprocessors.
        """
        # Duration in microseconds for model parity (e.g. CIC-IDS2017)
        duration_sec = max(self.last_time - self.start_time, 0.000001)
        duration_micro = max(duration_sec * 1_000_000.0, 1.0)

        # Safeguard division against zero
        flow_bytes_s = float(self.total_bytes / duration_sec)
        flow_pkts_s = float(self.total_packets / duration_sec)

        pkt_len_mean = self.packet_length_sum / self.packet_length_count
        pkt_len_variance = max(
            self.packet_length_sum_squares / self.packet_length_count
            - pkt_len_mean * pkt_len_mean,
            0.0,
        )
        pkt_len_std = math.sqrt(pkt_len_variance) if self.packet_length_count > 1 else 0.0

        ts_str = datetime.fromtimestamp(self.start_time, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

        return {
            # Metadata for routing, UI topology and correlation
            "Source IP": self.fwd_src_ip,
            "Destination IP": self.fwd_dst_ip,
            "Timestamp": ts_str,
            "source_type": self.source_type,
            "interface": self.interface,
            "_total_bytes": self.total_bytes,
            "_total_packets": self.total_packets,
            "_duration_seconds": round(duration_sec, 4),
            # Model features matching TrafficPreprocessor and trained models
            "Source Port": int(self.fwd_src_port),
            "Destination Port": int(self.fwd_dst_port),
            "Protocol": self.protocol,
            "Flow Duration": float(duration_micro),
            "Total Fwd Packets": int(self.fwd_packets),
            "Total Backward Packets": int(self.bwd_packets),
            "Flow Bytes/s": float(flow_bytes_s),
            "Flow Packets/s": float(flow_pkts_s),
            "Packet Length Mean": float(pkt_len_mean),
            "Packet Length Std": float(pkt_len_std),
            "SYN Flag Count": 1 if self.syn_count > 0 else 0,
            "ACK Flag Count": 1 if self.ack_count > 0 else 0,
        }


class FlowAggregator:
    """
    Thread-safe, bounded-memory bidirectional network flow accumulator.
    Aggregates incoming raw network packets into 5-tuple flow records.
    """

    def __init__(
        self,
        idle_timeout_sec: float = 2.0,
        active_timeout_sec: float = 5.0,
        max_active_flows: int = 5000,
    ):
        if max_active_flows < 1:
            raise ValueError("Maximum active flow count must be positive.")
        self.idle_timeout_sec = idle_timeout_sec
        self.active_timeout_sec = active_timeout_sec
        self.max_active_flows = max_active_flows
        self._flows: dict[tuple, FlowSession] = {}
        self._lock = threading.RLock()
        self.source_type = "offline"
        self.interface: str | None = None

    def set_source(self, source_type: str, interface: str | None = None) -> None:
        with self._lock:
            self.source_type = source_type
            self.interface = interface

    def _get_flow_key(self, src_ip: str, dst_ip: str, src_port: int, dst_port: int, proto: str) -> tuple:
        """Returns ordered canonical tuple key to support bidirectional tracking."""
        if (src_ip, src_port) <= (dst_ip, dst_port):
            return (src_ip, dst_ip, src_port, dst_port, proto.upper())
        return (dst_ip, src_ip, dst_port, src_port, proto.upper())

    def add_packet_dict(
        self,
        src_ip: str,
        dst_ip: str,
        src_port: int,
        dst_port: int,
        protocol: str,
        packet_len: int,
        timestamp: float | None = None,
        is_syn: bool = False,
        is_ack: bool = False,
        is_fin: bool = False,
        is_rst: bool = False,
        source_type: str | None = None,
        interface: str | None = None,
    ) -> dict[str, Any] | None:
        """
        Ingests a dictionary packet description. If the packet causes the flow
        to terminate (FIN/RST), the completed flow feature dictionary is returned immediately.
        """
        now = timestamp if timestamp is not None else time.time()
        key = self._get_flow_key(src_ip, dst_ip, src_port, dst_port, protocol)

        completed: FlowSession | None = None
        with self._lock:
            if key in self._flows:
                flow = self._flows[key]
                flow.add_packet(
                    src_ip=src_ip,
                    packet_len=packet_len,
                    timestamp=now,
                    is_syn=is_syn,
                    is_ack=is_ack,
                    is_fin=is_fin,
                    is_rst=is_rst,
                )
                if flow.is_closed or (now - flow.start_time >= self.active_timeout_sec):
                    completed = self._flows.pop(key)
            else:
                if len(self._flows) >= self.max_active_flows:
                    self._prune_oldest_locked()

                self._flows[key] = FlowSession(
                    src_ip=src_ip,
                    dst_ip=dst_ip,
                    src_port=src_port,
                    dst_port=dst_port,
                    protocol=protocol,
                    packet_len=packet_len,
                    timestamp=now,
                    is_syn=is_syn,
                    is_ack=is_ack,
                    is_fin=is_fin,
                    is_rst=is_rst,
                    source_type=source_type or self.source_type,
                    interface=interface if interface is not None else self.interface,
                )

                if is_fin or is_rst:
                    completed = self._flows.pop(key)

        return completed.to_feature_dict() if completed else None

    def add_packet_metadata(
        self,
        packet: PacketMetadata,
        source_type: str,
        interface: str | None = None,
    ) -> dict[str, Any] | None:
        return self.add_packet_dict(
            src_ip=packet.src_ip,
            dst_ip=packet.dst_ip,
            src_port=packet.src_port,
            dst_port=packet.dst_port,
            protocol=packet.protocol,
            packet_len=packet.packet_len,
            timestamp=packet.timestamp,
            is_syn=packet.is_syn,
            is_ack=packet.is_ack,
            is_fin=packet.is_fin,
            is_rst=packet.is_rst,
            source_type=source_type,
            interface=interface,
        )

    @staticmethod
    def parse_scapy_packet(packet: Any) -> PacketMetadata | None:
        """
        Extracts only bounded flow metadata from a Scapy packet.
        Packets without a trustworthy capture timestamp are rejected.
        """
        try:
            if packet.haslayer("IP"):
                ip_layer = packet.getlayer("IP")
                src_ip = ip_layer.src
                dst_ip = ip_layer.dst
            elif packet.haslayer("IPv6"):
                ip_layer = packet.getlayer("IPv6")
                src_ip = ip_layer.src
                dst_ip = ip_layer.dst
            else:
                return None

            pkt_len = len(packet)
            pkt_time = float(packet.time)
            if pkt_len <= 0 or not math.isfinite(pkt_time) or pkt_time < 0:
                return None
            datetime.fromtimestamp(pkt_time, tz=timezone.utc)

            proto = "OTHER"
            src_p = 0
            dst_p = 0
            is_syn = False
            is_ack = False
            is_fin = False
            is_rst = False

            if packet.haslayer("TCP"):
                proto = "TCP"
                tcp = packet.getlayer("TCP")
                src_p = int(tcp.sport)
                dst_p = int(tcp.dport)
                flags = getattr(tcp, "flags", None)
                if flags:
                    is_syn = bool("S" in flags)
                    is_ack = bool("A" in flags)
                    is_fin = bool("F" in flags)
                    is_rst = bool("R" in flags)
            elif packet.haslayer("UDP"):
                proto = "UDP"
                udp = packet.getlayer("UDP")
                src_p = int(udp.sport)
                dst_p = int(udp.dport)
            elif packet.haslayer("ICMP"):
                proto = "ICMP"
                src_p = 0
                dst_p = 0
            else:
                return None

            return PacketMetadata(
                src_ip=src_ip,
                dst_ip=dst_ip,
                src_port=src_p,
                dst_port=dst_p,
                protocol=proto,
                packet_len=pkt_len,
                timestamp=pkt_time,
                is_syn=is_syn,
                is_ack=is_ack,
                is_fin=is_fin,
                is_rst=is_rst,
            )
        except (AttributeError, OSError, TypeError, ValueError, OverflowError):
            return None

    def add_scapy_packet(
        self,
        packet: Any,
        interface: str | None = None,
    ) -> dict[str, Any] | None:
        metadata = self.parse_scapy_packet(packet)
        if metadata is None:
            return None
        return self.add_packet_metadata(
            metadata,
            source_type="local_packet_capture",
            interface=interface,
        )

    def flush_expired(self, current_time: float | None = None) -> list[dict[str, Any]]:
        """
        Finds all active flows that have exceeded idle timeout or active duration,
        removes them from tracker, and returns their computed feature dictionaries.
        """
        now = current_time if current_time is not None else time.time()
        with self._lock:
            expired_keys = [
                key
                for key, flow in self._flows.items()
                if (now - flow.last_time >= self.idle_timeout_sec)
                or (now - flow.start_time >= self.active_timeout_sec)
            ]
            expired = [self._flows.pop(key) for key in expired_keys]
        return [flow.to_feature_dict() for flow in expired]

    def clear(self):
        """Clears all active tracked flows."""
        with self._lock:
            self._flows.clear()

    @property
    def active_flow_count(self) -> int:
        with self._lock:
            return len(self._flows)

    def _prune_oldest_locked(self):
        """Prunes the oldest 10% of flows by start time when memory limit is reached."""
        num_to_prune = max(1, len(self._flows) // 10)
        sorted_keys = sorted(self._flows.keys(), key=lambda k: self._flows[k].start_time)
        for k in sorted_keys[:num_to_prune]:
            self._flows.pop(k, None)

