from dataclasses import replace
from datetime import datetime, timedelta, timezone
import ctypes
import ipaddress

import pytest

from app.services.etw_collector import (
    ByteDirection,
    EtwDecodeError,
    EtwMetadataCollector,
    EtwMetadataFlowAggregator,
    KernelNetworkEventDecoder,
    LifecycleEvent,
    TdhDecodedRecord,
    TdhEventRecordReader,
    TdhPropertySchema,
    UnsupportedEtwEventError,
    KERNEL_NETWORK_PROVIDER_GUID,
    _EVENT_DESCRIPTOR,
    _EVENT_PROPERTY_INFO,
    _TRACE_EVENT_INFO_HEADER,
)


BASE_TIME = datetime(2026, 12, 20, 7, 0, tzinfo=timezone.utc)
UINT32 = TdhPropertySchema(3, 8)
PORT = TdhPropertySchema(2, 15)
IPV4 = TdhPropertySchema(3, 16)
IPV6 = TdhPropertySchema(14, 17)


def make_record(
    *,
    event_id=10,
    version=0,
    provider=KERNEL_NETWORK_PROVIDER_GUID,
    timestamp=BASE_TIME,
    ipv6=False,
    reverse=False,
    properties=None,
    schema_overrides=None,
):
    family = 6 if ipv6 else 4
    address_schema = IPV6 if ipv6 else IPV4
    source_ip = "2001:db8::1" if ipv6 else "192.0.2.10"
    destination_ip = "2001:db8::2" if ipv6 else "198.51.100.20"
    source_port, destination_port = 43210, 443
    if reverse:
        source_ip, destination_ip = destination_ip, source_ip
        source_port, destination_port = destination_port, source_port

    values = {
        "PID": 1234,
        "saddr": source_ip,
        "daddr": destination_ip,
        "sport": source_port,
        "dport": destination_port,
        "connid": 77,
    }
    if event_id in {10, 11, 26, 27, 42, 43, 58, 59}:
        values["size"] = 128
    if properties:
        values.update(properties)

    schema = {
        "PID": UINT32,
        "saddr": address_schema,
        "daddr": address_schema,
        "sport": PORT,
        "dport": PORT,
        "connid": UINT32,
    }
    if "size" in values:
        schema["size"] = UINT32
    if schema_overrides:
        schema.update(schema_overrides)
    return TdhDecodedRecord(
        provider_guid=provider,
        event_id=event_id,
        version=version,
        timestamp=timestamp,
        properties=values,
        property_schema=schema,
    )


def decoded_event(**kwargs):
    return KernelNetworkEventDecoder().decode(make_record(**kwargs))


def test_tdh_structure_layout_matches_windows_abi():
    assert ctypes.sizeof(_EVENT_DESCRIPTOR) == 16
    assert ctypes.sizeof(_TRACE_EVENT_INFO_HEADER) == 112
    assert ctypes.sizeof(_EVENT_PROPERTY_INFO) == 24


def test_decoder_accepts_allowlisted_tcp_and_rejects_unknown_id_or_version():
    event = KernelNetworkEventDecoder().decode(make_record())
    assert event.protocol == "TCP"
    assert event.address_family == 4
    assert event.direction is ByteDirection.SENT
    assert event.byte_count == 128

    with pytest.raises(UnsupportedEtwEventError):
        KernelNetworkEventDecoder().decode(make_record(event_id=18))
    with pytest.raises(UnsupportedEtwEventError):
        KernelNetworkEventDecoder().decode(make_record(version=1))


def test_decoder_checks_provider_and_property_schema():
    with pytest.raises(UnsupportedEtwEventError):
        KernelNetworkEventDecoder().decode(
            make_record(provider="00000000-0000-0000-0000-000000000001")
        )

    with pytest.raises(EtwDecodeError, match="schema"):
        KernelNetworkEventDecoder().decode(
            make_record(schema_overrides={"sport": UINT32})
        )


def test_decoder_requires_a_timezone_normalized_timestamp():
    record = make_record(timestamp=BASE_TIME.replace(tzinfo=None))
    with pytest.raises(EtwDecodeError, match="timezone-aware"):
        KernelNetworkEventDecoder().decode(record)


def test_decoder_handles_ipv4_ipv6_and_rejects_family_mismatch():
    ipv4 = KernelNetworkEventDecoder().decode(make_record())
    ipv6 = KernelNetworkEventDecoder().decode(
        make_record(event_id=26, ipv6=True)
    )
    assert ipaddress.ip_address(ipv4.source_ip).version == 4
    assert ipv6.source_ip == "2001:db8::1"
    assert ipv6.address_family == 6

    with pytest.raises(EtwDecodeError, match="family"):
        KernelNetworkEventDecoder().decode(
            make_record(properties={"saddr": "2001:db8::1"})
        )


def test_decoder_rejects_missing_malformed_and_unallowlisted_values():
    missing = make_record()
    missing = replace(
        missing,
        properties={
            key: value for key, value in missing.properties.items() if key != "size"
        },
    )
    with pytest.raises(EtwDecodeError, match="missing"):
        KernelNetworkEventDecoder().decode(missing)

    with pytest.raises(EtwDecodeError, match="numeric"):
        KernelNetworkEventDecoder().decode(
            make_record(properties={"sport": True})
        )
    with pytest.raises(EtwDecodeError, match="address"):
        KernelNetworkEventDecoder().decode(
            make_record(properties={"saddr": "not-an-address"})
        )
    with pytest.raises(EtwDecodeError, match="unallowlisted"):
        KernelNetworkEventDecoder().decode(
            make_record(properties={"payload": b"private"})
        )


class FakeTdhApi:
    def __init__(self, record):
        self.record = record
        self.read_fields = []
        self.schema_read = False

    def get_event_identity(self, _record):
        return (
            self.record.provider_guid,
            self.record.event_id,
            self.record.version,
        )

    def get_event_schema(self, _record):
        self.schema_read = True
        return self.record.property_schema

    def get_property(self, _record, name):
        self.read_fields.append(name)
        value = self.record.properties[name]
        if name in {"saddr", "daddr"}:
            return ipaddress.ip_address(value).packed
        return int(value).to_bytes(4 if name in {"PID", "size", "connid"} else 2, "little")


def test_tdh_reader_validates_schema_and_reads_only_allowlisted_fields():
    source_record = make_record(ipv6=True, event_id=26)
    api = FakeTdhApi(source_record)
    decoded = TdhEventRecordReader(api).read(object(), BASE_TIME)
    event = KernelNetworkEventDecoder().decode(decoded)

    assert event.source_ip == "2001:db8::1"
    assert event.byte_count == 128
    assert set(api.read_fields) == {
        "PID",
        "saddr",
        "daddr",
        "sport",
        "dport",
        "connid",
        "size",
    }
    assert "payload" not in api.read_fields


def test_tdh_reader_fails_visibly_on_incompatible_or_unsupported_schema():
    source_record = make_record(schema_overrides={"dport": UINT32})
    api = FakeTdhApi(source_record)
    with pytest.raises(EtwDecodeError, match="schema"):
        TdhEventRecordReader(api).read(object(), BASE_TIME)
    assert api.read_fields == []

    unsupported_api = FakeTdhApi(make_record(event_id=99))
    with pytest.raises(UnsupportedEtwEventError):
        TdhEventRecordReader(unsupported_api).read(object(), BASE_TIME)
    assert not unsupported_api.schema_read


def test_tdh_reader_rejects_unexpected_property_size():
    class TruncatedTdhApi(FakeTdhApi):
        def get_property(self, _record, name):
            if name == "size":
                return b"\x01"
            return super().get_property(_record, name)

    api = TruncatedTdhApi(make_record())
    with pytest.raises(EtwDecodeError, match="binary length"):
        TdhEventRecordReader(api).read(object(), BASE_TIME)


def test_aggregator_correlates_directional_bytes_and_out_of_order_records():
    aggregator = EtwMetadataFlowAggregator()
    sent = decoded_event(event_id=10, timestamp=BASE_TIME + timedelta(seconds=2))
    received = decoded_event(
        event_id=11,
        timestamp=BASE_TIME + timedelta(seconds=1),
        reverse=True,
    )
    assert aggregator.add_event(sent).accepted
    assert aggregator.add_event(received).accepted

    [flow] = aggregator.flush_expired(BASE_TIME + timedelta(seconds=1000))
    assert flow.bytes_sent == 128
    assert flow.bytes_received == 128
    assert flow.first_seen == BASE_TIME + timedelta(seconds=1)
    assert flow.last_seen == BASE_TIME + timedelta(seconds=2)
    assert flow.out_of_order_event_count == 1
    assert "out_of_order_events_observed" in flow.data_quality
    assert flow.source_type == "windows_etw_metadata"


def test_aggregator_deduplicates_records_without_inventing_packet_counts():
    aggregator = EtwMetadataFlowAggregator()
    event = decoded_event()
    assert aggregator.add_event(event).accepted
    duplicate = aggregator.add_event(event)
    assert duplicate.duplicate

    [flow] = aggregator.flush_expired(BASE_TIME + timedelta(seconds=901))
    assert flow.bytes_sent == 128
    assert flow.bytes_received is None
    assert flow.observed_event_count == 1
    assert not hasattr(flow, "packet_count")
    assert not hasattr(flow, "packet_length_mean")


def test_aggregator_tracks_tcp_lifecycle_and_missing_lifecycle_events():
    aggregator = EtwMetadataFlowAggregator()
    established = decoded_event(event_id=15)
    data = decoded_event(event_id=10, timestamp=BASE_TIME + timedelta(seconds=1))
    closed = decoded_event(event_id=13, timestamp=BASE_TIME + timedelta(seconds=2))
    aggregator.add_event(established)
    aggregator.add_event(data)
    completed = aggregator.add_event(closed).completed_flow

    assert completed is not None
    assert completed.established_at == BASE_TIME
    assert completed.closed_at == BASE_TIME + timedelta(seconds=2)
    assert completed.bytes_sent == 128
    assert aggregator.active_flow_count == 0

    later_data = decoded_event(
        event_id=10, timestamp=BASE_TIME + timedelta(seconds=10)
    )
    aggregator.add_event(later_data)
    [expired] = aggregator.flush_expired(BASE_TIME + timedelta(seconds=911))
    assert "established_event_not_observed" in expired.data_quality
    assert "close_event_not_observed" in expired.data_quality


def test_aggregator_applies_udp_idle_expiry_and_bounded_capacity():
    aggregator = EtwMetadataFlowAggregator(
        max_active_flows=1,
        udp_idle_timeout_sec=10,
        tcp_idle_timeout_sec=30,
    )
    first = decoded_event(event_id=42)
    second = decoded_event(
        event_id=42,
        properties={"connid": 78, "sport": 43211},
    )
    assert aggregator.add_event(first).accepted
    assert aggregator.add_event(second).dropped
    assert aggregator.dropped_event_count == 1

    [expired] = aggregator.flush_expired(BASE_TIME + timedelta(seconds=10))
    assert expired.protocol == "UDP"
    assert expired.bytes_sent == 128
    assert aggregator.active_flow_count == 0


def test_lifecycle_record_without_byte_data_does_not_invent_zero_counts():
    record = make_record(event_id=15)
    event = KernelNetworkEventDecoder().decode(record)
    assert event.byte_count is None
    assert event.direction is None

    aggregator = EtwMetadataFlowAggregator()
    aggregator.add_event(event)
    [flow] = aggregator.flush_expired(BASE_TIME + timedelta(seconds=901))
    assert flow.bytes_sent is None
    assert flow.bytes_received is None
    assert "no_byte_events_observed" in flow.data_quality


def test_collector_status_never_claims_running_and_counts_rejected_events():
    collector = EtwMetadataCollector()
    initial = collector.get_status()
    assert initial.collector_state == "not_started"
    assert initial.provider_available is None
    assert initial.schema_compatible is None

    collector.process_decoded_record(make_record())
    collector.process_decoded_record(make_record(event_id=99))
    invalid = make_record(schema_overrides={"sport": UINT32})
    collector.process_decoded_record(invalid)

    status = collector.get_status()
    assert status.collector_state == "not_started"
    assert status.event_count == 1
    assert status.unsupported_event_count == 1
    assert status.invalid_event_count == 1
    assert status.provider_available is True
    assert status.schema_compatible is False
    assert status.reason
