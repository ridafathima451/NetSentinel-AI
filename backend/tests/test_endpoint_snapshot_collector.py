from dataclasses import fields
import ipaddress
import socket
import struct

import pytest

from app.services.endpoint_snapshot_collector import (
    CollectorStoppedError,
    EndpointApiError,
    EndpointChangeType,
    EndpointRecord,
    EndpointSnapshotCollector,
    EndpointTableData,
    PollIntervalError,
    WindowsEndpointApi,
    _Tcp4Row,
    _Tcp6Row,
    _Udp6Row,
)


def tcp_record(
    *,
    family=4,
    local="192.0.2.10",
    remote="198.51.100.20",
    local_port=50000,
    remote_port=443,
    process_id=1234,
    state=5,
):
    return EndpointRecord(
        protocol="TCP",
        address_family=family,
        process_id=process_id,
        local_address=local,
        local_port=local_port,
        remote_address=remote,
        remote_port=remote_port,
        tcp_state=state,
    )


def udp_record(*, family=4, local="192.0.2.10", local_port=5353, process_id=1234):
    return EndpointRecord(
        protocol="UDP",
        address_family=family,
        process_id=process_id,
        local_address=local,
        local_port=local_port,
    )


class FakeEndpointApi:
    def __init__(self):
        self.tables = {
            ("tcp", 4): EndpointTableData(()),
            ("tcp", 6): EndpointTableData(()),
            ("udp", 4): EndpointTableData(()),
            ("udp", 6): EndpointTableData(()),
        }
        self.calls = []

    def get_tcp_table(self, address_family):
        return self._get("tcp", address_family)

    def get_udp_table(self, address_family):
        return self._get("udp", address_family)

    def _get(self, protocol, family):
        source = (protocol, family)
        self.calls.append(source)
        table = self.tables[source]
        if isinstance(table, Exception):
            raise table
        return table

    def set_records(self, protocol, family, *records):
        self.tables[(protocol, family)] = EndpointTableData(tuple(records))


def parse_native_table(row_type, row_bytes, decoder, max_entries=100):
    api = object.__new__(WindowsEndpointApi)
    api.max_entries_per_table = max_entries
    return api._parse_table(
        struct.pack("<I", len(row_bytes)) + b"".join(row_bytes),
        row_type,
        decoder,
        "test",
    )


def test_native_tcp4_parser_decodes_network_order_fields():
    local = ipaddress.IPv4Address("192.0.2.10").packed
    remote = ipaddress.IPv4Address("198.51.100.20").packed
    row = struct.pack(
        "<6I",
        5,
        int.from_bytes(local, "little"),
        socket.htons(54321),
        int.from_bytes(remote, "little"),
        socket.htons(443),
        321,
    )
    result = parse_native_table(
        _Tcp4Row,
        [row],
        WindowsEndpointApi._decode_tcp4,
    )
    record = result.records[0]
    assert (record.local_address, record.local_port) == ("192.0.2.10", 54321)
    assert (record.remote_address, record.remote_port) == ("198.51.100.20", 443)
    assert record.process_id == 321
    assert record.tcp_state == 5


def test_native_tcp_listener_does_not_claim_a_remote_peer():
    row = struct.pack("<6I", 2, 0, socket.htons(8080), 0, 0, 55)
    result = parse_native_table(_Tcp4Row, [row], WindowsEndpointApi._decode_tcp4)
    listener = result.records[0]
    assert listener.local_port == 8080
    assert listener.remote_address is None
    assert listener.remote_port is None


def test_native_ipv6_tcp_and_udp_parsers_keep_scope_and_no_udp_peer():
    local = ipaddress.IPv6Address("fe80::1").packed
    remote = ipaddress.IPv6Address("2001:db8::2").packed
    tcp_row = struct.pack(
        "<16sII16sIIII",
        local,
        7,
        socket.htons(50000),
        remote,
        9,
        socket.htons(80),
        5,
        22,
    )
    tcp_result = parse_native_table(
        _Tcp6Row, [tcp_row], WindowsEndpointApi._decode_tcp6
    )
    tcp = tcp_result.records[0]
    assert tcp.local_address == "fe80::1"
    assert tcp.local_scope_id == 7
    assert tcp.remote_address == "2001:db8::2"
    assert tcp.remote_scope_id == 9
    assert tcp.remote_port == 80

    udp_row = struct.pack(
        "<16sIII",
        local,
        7,
        socket.htons(5353),
        22,
    )
    udp_result = parse_native_table(
        _Udp6Row, [udp_row], WindowsEndpointApi._decode_udp6
    )
    udp = udp_result.records[0]
    assert udp.local_address == "fe80::1"
    assert udp.local_scope_id == 7
    assert udp.local_port == 5353
    assert udp.remote_address is None
    assert udp.remote_port is None


def test_native_parser_reports_truncated_and_bounded_tables():
    api = object.__new__(WindowsEndpointApi)
    api.max_entries_per_table = 1
    with pytest.raises(EndpointApiError):
        api._parse_table(
            b"\x01\x00\x00\x00",
            _Tcp4Row,
            WindowsEndpointApi._decode_tcp4,
            "test",
        )

    record_a = struct.pack("<6I", 5, 0, 0, 0, 0, 1)
    record_b = struct.pack("<6I", 5, 0, 0, 0, 0, 2)
    result = parse_native_table(
        _Tcp4Row,
        [record_a, record_b],
        WindowsEndpointApi._decode_tcp4,
        max_entries=1,
    )
    assert len(result.records) == 1
    assert not result.complete
    assert result.dropped_count == 1


def test_snapshot_tracks_new_changed_and_disappeared_tcp_endpoints():
    api = FakeEndpointApi()
    collector = EndpointSnapshotCollector(api, platform_name="win32", min_poll_interval_sec=0)
    original = tcp_record()
    api.set_records("tcp", 4, original)
    first = collector.poll_once()
    assert [change.change_type for change in first.changes] == [EndpointChangeType.NEW]

    changed = tcp_record(state=4)
    api.set_records("tcp", 4, changed)
    second = collector.poll_once()
    assert [(change.change_type, change.after.tcp_state) for change in second.changes] == [
        (EndpointChangeType.CHANGED, 4)
    ]

    api.set_records("tcp", 4)
    third = collector.poll_once()
    assert [change.change_type for change in third.changes] == [
        EndpointChangeType.DISAPPEARED
    ]
    assert third.changes[0].before == changed


def test_ipv4_ipv6_and_udp_snapshots_do_not_claim_remote_peers():
    api = FakeEndpointApi()
    collector = EndpointSnapshotCollector(api, platform_name="win32", min_poll_interval_sec=0)
    tcp4 = tcp_record()
    tcp6 = tcp_record(
        family=6,
        local="2001:db8::1",
        remote="2001:db8::2",
    )
    udp4 = udp_record()
    udp6 = udp_record(family=6, local="2001:db8::53")
    api.set_records("tcp", 4, tcp4)
    api.set_records("tcp", 6, tcp6)
    api.set_records("udp", 4, udp4)
    api.set_records("udp", 6, udp6)

    result = collector.poll_once()
    assert result.complete
    assert len(result.changes) == 4
    assert result.status.source_type == "endpoint_snapshot"
    assert result.status.tcp_endpoint_count == 2
    assert result.status.udp_endpoint_count == 2
    assert udp4.remote_address is None and udp4.remote_port is None
    assert udp6.remote_address is None and udp6.remote_port is None


def test_duplicate_records_are_deduplicated_and_counted():
    api = FakeEndpointApi()
    collector = EndpointSnapshotCollector(api, platform_name="win32", min_poll_interval_sec=0)
    record = tcp_record()
    api.set_records("tcp", 4, record, record)

    result = collector.poll_once()
    assert len(result.changes) == 1
    assert result.status.tcp_endpoint_count == 1
    assert result.status.duplicate_record_count == 1


def test_incomplete_or_malformed_poll_does_not_report_disappearance():
    api = FakeEndpointApi()
    collector = EndpointSnapshotCollector(api, platform_name="win32", min_poll_interval_sec=0)
    existing = tcp_record()
    api.set_records("tcp", 4, existing)
    collector.poll_once()

    malformed = EndpointRecord(
        protocol="TCP",
        address_family=4,
        process_id=1234,
        local_address="192.0.2.10",
        local_port="bad",
        remote_address="198.51.100.20",
        remote_port=443,
        tcp_state=5,
    )
    api.tables[("tcp", 4)] = EndpointTableData((malformed,))
    result = collector.poll_once()
    assert not result.complete
    assert not result.changes
    assert result.status.invalid_record_count == 1
    assert result.status.tcp_endpoint_count == 1
    assert result.status.source_errors["tcp_ipv4"] == "incomplete_snapshot"


def test_failed_source_is_explicit_and_recovers_without_false_removals():
    api = FakeEndpointApi()
    collector = EndpointSnapshotCollector(api, platform_name="win32", min_poll_interval_sec=0)
    existing = tcp_record()
    api.set_records("tcp", 4, existing)
    collector.poll_once()

    api.tables[("tcp", 4)] = EndpointApiError("GetExtendedTcpTable", 5)
    failed = collector.poll_once()
    assert not failed.complete
    assert failed.status.source_errors["tcp_ipv4"] == "access_denied"
    assert failed.status.tcp_endpoint_count == 1
    assert not any(c.change_type is EndpointChangeType.DISAPPEARED for c in failed.changes)
    assert failed.table_snapshots["tcp_ipv4"].status == "unavailable"
    assert failed.table_snapshots["tcp_ipv4"].endpoints == ()

    api.set_records("tcp", 4, existing)
    recovered = collector.poll_once()
    assert recovered.complete
    assert recovered.status.last_successful_poll_at is not None
    assert recovered.status.collector_state == "ready"


def test_capacity_is_bounded_and_truncation_is_disclosed():
    api = FakeEndpointApi()
    collector = EndpointSnapshotCollector(
        api,
        platform_name="win32",
        max_entries_per_table=1,
        min_poll_interval_sec=0,
    )
    api.set_records(
        "tcp",
        4,
        tcp_record(local_port=50000),
        tcp_record(local_port=50001),
    )
    result = collector.poll_once()
    assert not result.complete
    assert result.status.tcp_endpoint_count == 1
    assert result.status.dropped_record_count == 1
    assert result.status.source_errors["tcp_ipv4"] == "incomplete_snapshot"


def test_unsupported_platform_and_shutdown_are_explicit():
    collector = EndpointSnapshotCollector(platform_name="linux")
    assert collector.get_status().collector_state == "unsupported_platform"
    result = collector.poll_once()
    assert not result.complete
    assert result.status.poll_count == 0

    api = FakeEndpointApi()
    windows_collector = EndpointSnapshotCollector(
        api, platform_name="win32", min_poll_interval_sec=0
    )
    stopped = windows_collector.stop()
    assert stopped.collector_state == "stopped"
    with pytest.raises(CollectorStoppedError):
        windows_collector.poll_once()


def test_polling_is_rate_limited_without_spawning_a_worker():
    api = FakeEndpointApi()
    now = [10.0]
    collector = EndpointSnapshotCollector(
        api,
        platform_name="win32",
        min_poll_interval_sec=1.0,
        monotonic_clock=lambda: now[0],
    )
    collector.poll_once()
    call_count = len(api.calls)
    with pytest.raises(PollIntervalError):
        collector.poll_once()
    assert len(api.calls) == call_count
    now[0] += 1.0
    assert collector.poll_once().complete


def test_records_have_no_packet_or_payload_counter_fields():
    record_fields = {field.name for field in fields(EndpointRecord)}
    assert not record_fields.intersection(
        {"bytes", "byte_count", "packets", "packet_count", "payload", "packet_length"}
    )
    udp = udp_record()
    assert udp.remote_address is None
    assert udp.remote_port is None
