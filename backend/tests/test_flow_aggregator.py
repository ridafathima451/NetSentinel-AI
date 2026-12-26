from concurrent.futures import ThreadPoolExecutor
import threading
import time
from types import SimpleNamespace

from app.services.flow_aggregator import FlowAggregator, FlowSession


class PacketFixture:
    def __init__(self, timestamp=None):
        self.layers = {
            "IP": SimpleNamespace(src="192.0.2.10", dst="198.51.100.20"),
            "TCP": SimpleNamespace(sport=43210, dport=443, flags="SA"),
        }
        if timestamp is not None:
            self.time = timestamp

    def haslayer(self, layer):
        return layer in self.layers

    def getlayer(self, layer):
        return self.layers[layer]

    def __len__(self):
        return 64


def test_flow_session_bidirectional_aggregation():
    now = time.time()
    session = FlowSession(
        src_ip="192.168.1.10",
        dst_ip="192.168.1.50",
        src_port=54321,
        dst_port=80,
        protocol="TCP",
        packet_len=66,
        timestamp=now,
        is_syn=True,
    )

    # Server replies in reverse direction
    session.add_packet(
        src_ip="192.168.1.50",
        packet_len=66,
        timestamp=now + 0.01,
        is_syn=True,
        is_ack=True,
    )

    # Client acks and sends payload
    session.add_packet(
        src_ip="192.168.1.10",
        packet_len=500,
        timestamp=now + 0.05,
        is_ack=True,
    )

    assert session.total_packets == 3
    assert session.fwd_packets == 2
    assert session.bwd_packets == 1
    assert session.total_bytes == 632
    assert session.syn_count == 2
    assert session.ack_count == 2

    # Check 12 flow features
    feats = session.to_feature_dict()
    assert feats["Source IP"] == "192.168.1.10"
    assert feats["Destination IP"] == "192.168.1.50"
    assert feats["Source Port"] == 54321
    assert feats["Destination Port"] == 80
    assert feats["Protocol"] == "TCP"
    assert feats["Total Fwd Packets"] == 2
    assert feats["Total Backward Packets"] == 1
    assert feats["Flow Duration"] > 0
    assert feats["Flow Bytes/s"] > 0
    assert feats["Flow Packets/s"] > 0
    assert feats["Packet Length Mean"] > 0
    assert feats["SYN Flag Count"] == 1
    assert feats["ACK Flag Count"] == 1


def test_flow_aggregator_serializes_concurrent_updates_and_flushes():
    aggregator = FlowAggregator(idle_timeout_sec=1000, active_timeout_sec=5000)
    start = time.time()
    aggregator.add_packet_dict(
        "192.0.2.1", "198.51.100.1", 12345, 443, "TCP", 64, timestamp=start
    )
    done = threading.Event()

    def update_packets(worker_id):
        for packet_index in range(100):
            aggregator.add_packet_dict(
                "192.0.2.1",
                "198.51.100.1",
                12345,
                443,
                "TCP",
                64,
                timestamp=start + worker_id + packet_index / 1000,
            )

    def inspect_flow_state():
        while not done.is_set():
            assert aggregator.active_flow_count <= 1
            assert aggregator.flush_expired(current_time=start + 10) == []

    with ThreadPoolExecutor(max_workers=9) as executor:
        inspector = executor.submit(inspect_flow_state)
        try:
            updates = [
                executor.submit(update_packets, worker_id)
                for worker_id in range(8)
            ]
            for future in updates:
                future.result()
        finally:
            done.set()
            inspector.result()

    completed = aggregator.flush_expired(current_time=start + 6000)
    assert len(completed) == 1
    assert completed[0]["_total_packets"] == 801
    assert completed[0]["_total_bytes"] == 801 * 64
    assert aggregator.active_flow_count == 0


def test_flow_aggregator_enforces_active_flow_limit():
    aggregator = FlowAggregator(max_active_flows=3)
    for index in range(50):
        aggregator.add_packet_dict(
            f"192.0.2.{index + 1}",
            "198.51.100.1",
            10000 + index,
            443,
            "TCP",
            64,
            timestamp=time.time(),
        )
        assert aggregator.active_flow_count <= 3


def test_scapy_packet_parser_extracts_only_metadata_and_requires_timestamp():
    packet = PacketFixture(timestamp=time.time())
    metadata = FlowAggregator.parse_scapy_packet(packet)

    assert metadata is not None
    assert metadata.src_ip == "192.0.2.10"
    assert metadata.dst_ip == "198.51.100.20"
    assert metadata.src_port == 43210
    assert metadata.dst_port == 443
    assert metadata.protocol == "TCP"
    assert metadata.packet_len == 64
    assert metadata.is_syn is True
    assert not hasattr(metadata, "payload")
    assert FlowAggregator.parse_scapy_packet(PacketFixture()) is None

    packet.layers["TCP"].flags = "FA"
    fixture_flow = FlowAggregator().add_scapy_packet(
        packet,
        interface="fixture-interface",
    )
    assert fixture_flow is not None
    assert fixture_flow["source_type"] == "local_packet_capture"
    assert fixture_flow["interface"] == "fixture-interface"


def test_flow_source_is_preserved_in_features():
    aggregator = FlowAggregator(idle_timeout_sec=0.1)
    aggregator.set_source("simulation")
    now = time.time()
    aggregator.add_packet_dict(
        "192.0.2.1", "198.51.100.1", 12345, 443, "TCP", 64, timestamp=now
    )

    expired = aggregator.flush_expired(current_time=now + 1)

    assert expired[0]["source_type"] == "simulation"
    assert expired[0]["interface"] is None


def test_flow_aggregator_timeout_and_flush():
    aggregator = FlowAggregator(idle_timeout_sec=0.1, active_timeout_sec=0.2)
    now = time.time()

    aggregator.add_packet_dict(
        src_ip="10.0.0.1",
        dst_ip="10.0.0.2",
        src_port=1234,
        dst_port=80,
        protocol="TCP",
        packet_len=100,
        timestamp=now,
    )

    assert aggregator.active_flow_count == 1

    # Before timeout, flush returns nothing
    expired = aggregator.flush_expired(current_time=now + 0.05)
    assert len(expired) == 0

    # After timeout, flow flushes out
    expired = aggregator.flush_expired(current_time=now + 0.15)
    assert len(expired) == 1
    assert expired[0]["Source IP"] == "10.0.0.1"
    assert aggregator.active_flow_count == 0


def test_flow_aggregator_fin_rst_immediate_close():
    aggregator = FlowAggregator()
    now = time.time()

    # Initial packet
    completed = aggregator.add_packet_dict(
        src_ip="10.0.0.5",
        dst_ip="10.0.0.9",
        src_port=4444,
        dst_port=22,
        protocol="TCP",
        packet_len=60,
        timestamp=now,
    )
    assert completed is None
    assert aggregator.active_flow_count == 1

    # FIN closes flow immediately
    completed = aggregator.add_packet_dict(
        src_ip="10.0.0.9",
        dst_ip="10.0.0.5",
        src_port=22,
        dst_port=4444,
        protocol="TCP",
        packet_len=54,
        timestamp=now + 0.01,
        is_fin=True,
    )
    assert completed is not None
    assert completed["Destination Port"] == 22
    assert aggregator.active_flow_count == 0

