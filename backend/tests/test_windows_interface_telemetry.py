import ctypes
import uuid

import pytest

from app.services.windows_interface_telemetry import (
    COUNTER_FIELDS,
    InterfaceCounterApiError,
    InterfaceCounterRecord,
    InterfaceCounterTable,
    InterfaceCounterValues,
    TelemetryCollectorStoppedError,
    TelemetryPollIntervalError,
    WindowsInterfaceCounterApi,
    WindowsInterfaceTelemetryCollector,
    _MibIfRow2,
    _MibIfTable2,
)


SOURCE = "windows_interface_counters"
GUID_A = "00112233-4455-6677-8899-aabbccddeeff"
GUID_B = "10112233-4455-6677-8899-aabbccddeeff"


def counter_values(**overrides):
    values = {name: 0 for name in COUNTER_FIELDS}
    values.update(overrides)
    return InterfaceCounterValues(**values)


def interface_record(
    *,
    guid=GUID_A,
    index=12,
    alias="Test Adapter",
    status=1,
    **counter_overrides,
):
    return InterfaceCounterRecord(
        interface_guid=guid,
        interface_index=index,
        alias=alias,
        oper_status=status,
        counters=counter_values(**counter_overrides),
    )


class FakeInterfaceCounterApi:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def get_interface_counters(self):
        self.calls += 1
        if not self.responses:
            return InterfaceCounterTable(())
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def test_documented_mib_if_row2_layout_and_native_counter_decoding():
    assert ctypes.sizeof(_MibIfRow2) == 1352
    assert _MibIfTable2.table.offset == 8
    assert _MibIfRow2.in_octets.offset == 1208
    assert _MibIfRow2.out_octets.offset == 1280

    table = _MibIfTable2()
    table.num_entries = 1
    row = table.table[0]
    row.interface_index = 12
    row.interface_guid[:] = uuid.UUID(GUID_A).bytes_le
    for index, codepoint in enumerate("Local Ethernet"):
        row.alias[index] = ord(codepoint)
    row.oper_status = 1
    row.in_octets = 10000
    row.in_unicast_packets = 40
    row.in_non_unicast_packets = 5
    row.out_octets = 20000
    row.out_unicast_packets = 50
    row.out_non_unicast_packets = 2

    result = WindowsInterfaceCounterApi._parse_table(ctypes.addressof(table), 10)

    assert result.complete
    assert len(result.records) == 1
    record = result.records[0]
    assert record.interface_guid == GUID_A
    assert record.alias == "Local Ethernet"
    assert record.counters.in_octets == 10000
    assert record.counters.in_unicast_packets == 40
    assert record.counters.in_non_unicast_packets == 5
    assert record.counters.out_octets == 20000
    assert record.counters.out_unicast_packets == 50


def test_native_table_is_capped_and_partial_when_interfaces_are_omitted():
    raw = ctypes.create_string_buffer(
        _MibIfTable2.table.offset + 2 * ctypes.sizeof(_MibIfRow2)
    )
    ctypes.cast(raw, ctypes.POINTER(ctypes.c_uint32)).contents.value = 2
    for index, guid in enumerate((GUID_A, GUID_B)):
        row_address = (
            ctypes.addressof(raw)
            + _MibIfTable2.table.offset
            + index * ctypes.sizeof(_MibIfRow2)
        )
        row = ctypes.cast(row_address, ctypes.POINTER(_MibIfRow2)).contents
        row.interface_index = index + 1
        row.interface_guid[:] = uuid.UUID(guid).bytes_le
        row.oper_status = 1

    result = WindowsInterfaceCounterApi._parse_table(ctypes.addressof(raw), 1)

    assert not result.complete
    assert len(result.records) == 1
    assert result.dropped_count == 1


def test_native_api_frees_the_os_table_after_copying_rows():
    table = _MibIfTable2()
    table.num_entries = 1
    table.table[0].interface_index = 12
    table.table[0].interface_guid[:] = uuid.UUID(GUID_A).bytes_le
    table.table[0].oper_status = 1
    freed = []
    api = object.__new__(WindowsInterfaceCounterApi)

    def get_table(output_pointer):
        ctypes.cast(output_pointer, ctypes.POINTER(ctypes.c_void_p)).contents.value = (
            ctypes.addressof(table)
        )
        return 0

    api._get_if_table = get_table
    api._free_mib_table = lambda pointer: freed.append(pointer.value)

    result = api.get_interface_counters()

    assert result.complete
    assert len(result.records) == 1
    assert freed == [ctypes.addressof(table)]


def test_native_api_frees_the_os_table_when_row_parsing_raises(monkeypatch):
    table = _MibIfTable2()
    freed = []
    api = object.__new__(WindowsInterfaceCounterApi)

    def get_table(output_pointer):
        ctypes.cast(output_pointer, ctypes.POINTER(ctypes.c_void_p)).contents.value = (
            ctypes.addressof(table)
        )
        return 0

    def fail_parsing(_address, _max_interfaces):
        raise RuntimeError("controlled parser failure")

    api._get_if_table = get_table
    api._free_mib_table = lambda pointer: freed.append(pointer.value)
    monkeypatch.setattr(
        WindowsInterfaceCounterApi, "_parse_table", staticmethod(fail_parsing)
    )

    with pytest.raises(RuntimeError, match="controlled parser failure"):
        api.get_interface_counters()

    assert freed == [ctypes.addressof(table)]


def test_first_poll_is_cumulative_baseline_then_produces_real_interval_delta():
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable(
            (interface_record(in_octets=1000, out_octets=2000, in_unicast_packets=10),)
        ),
        InterfaceCounterTable(
            (interface_record(in_octets=1600, out_octets=2600, in_unicast_packets=16),)
        ),
    )
    monotonic = [0.0]
    collector = WindowsInterfaceTelemetryCollector(
        api,
        platform_name="win32",
        min_poll_interval_seconds=1,
        monotonic_clock=lambda: monotonic[0],
    )

    baseline = collector.poll_once()
    assert baseline.complete
    assert baseline.samples[0].measurement_status == "baseline"
    assert baseline.samples[0].interval_delta is None
    assert baseline.samples[0].in_octets_per_second is None
    assert baseline.samples[0].measurement_type == "per_interface_counter_delta"
    assert baseline.samples[0].source_type == SOURCE

    monotonic[0] = 2.0
    measured = collector.poll_once()
    sample = measured.samples[0]
    assert sample.measurement_status == "measured"
    assert sample.interval_seconds == 2.0
    assert sample.cumulative.in_octets == 1600
    assert sample.interval_delta.in_octets == 600
    assert sample.interval_delta.in_unicast_packets == 6
    assert sample.in_octets_per_second == 300
    assert sample.out_octets_per_second == 300


def test_counter_reset_or_wrap_does_not_create_negative_deltas_and_recovers():
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable(
            (interface_record(in_octets=(1 << 64) - 5, out_octets=100),)
        ),
        InterfaceCounterTable((interface_record(in_octets=3, out_octets=1),)),
        InterfaceCounterTable((interface_record(in_octets=10, out_octets=8),)),
    )
    monotonic = [0.0]
    collector = WindowsInterfaceTelemetryCollector(
        api,
        platform_name="win32",
        min_poll_interval_seconds=0,
        monotonic_clock=lambda: monotonic[0],
    )

    collector.poll_once()
    monotonic[0] = 1.0
    decreased = collector.poll_once().samples[0]
    assert decreased.measurement_status == "counter_reset_or_wrap"
    assert decreased.interval_delta is None
    assert decreased.in_octets_per_second is None

    monotonic[0] = 2.0
    recovered = collector.poll_once().samples[0]
    assert recovered.measurement_status == "measured"
    assert recovered.interval_delta.in_octets == 7
    assert recovered.interval_delta.out_octets == 7


def test_partial_table_does_not_remove_unobserved_interface_baselines():
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable((interface_record(), interface_record(guid=GUID_B, index=13))),
        InterfaceCounterTable((interface_record(in_octets=10),), complete=False, dropped_count=1),
        InterfaceCounterTable((interface_record(in_octets=20),)),
    )
    collector = WindowsInterfaceTelemetryCollector(
        api, platform_name="win32", min_poll_interval_seconds=0
    )

    initial = collector.poll_once()
    partial = collector.poll_once()
    assert not partial.complete
    assert partial.status.collector_state == "degraded"
    assert partial.status.interface_count == 1
    assert partial.status.dropped_interface_count == 1
    assert partial.samples[0].measurement_status == "measured"
    assert collector._previous.keys() == {GUID_A, GUID_B}
    assert partial.status.last_successful_poll_at == initial.status.last_successful_poll_at

    complete = collector.poll_once()
    assert complete.complete
    assert collector._previous.keys() == {GUID_A}
    assert complete.status.last_successful_poll_at == complete.status.last_poll_at


def test_duplicate_and_malformed_rows_are_rejected_and_mark_the_snapshot_partial():
    malformed = interface_record(in_octets=-1)
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable(
            (interface_record(), interface_record(in_octets=10), malformed)
        )
    )
    result = WindowsInterfaceTelemetryCollector(
        api, platform_name="win32", min_poll_interval_seconds=0
    ).poll_once()

    assert not result.complete
    assert len(result.samples) == 1
    assert result.status.duplicate_interface_count == 1
    assert result.status.invalid_interface_count == 1
    assert result.status.error_code == "incomplete_snapshot"
    assert result.status.last_successful_poll_at is None


def test_permission_failure_is_explicit_and_recovers_without_raw_error_text():
    api = FakeInterfaceCounterApi(
        InterfaceCounterApiError("GetIfTable2", 5),
        InterfaceCounterTable((interface_record(),)),
    )
    collector = WindowsInterfaceTelemetryCollector(
        api, platform_name="win32", min_poll_interval_seconds=0
    )

    failed = collector.poll_once()
    assert not failed.complete
    assert failed.status.collector_state == "unavailable"
    assert failed.status.permission_status == "denied"
    assert failed.status.error_code == "access_denied"
    assert "private" not in (failed.status.reason or "")

    recovered = collector.poll_once()
    assert recovered.complete
    assert recovered.status.permission_status == "allowed"
    assert recovered.samples[0].measurement_status == "baseline"


def test_poll_failure_produces_no_zero_sample_and_next_delta_spans_the_gap():
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable((interface_record(in_octets=100),)),
        InterfaceCounterApiError("GetIfTable2", 123),
        InterfaceCounterTable((interface_record(in_octets=400),)),
    )
    monotonic = [0.0]
    collector = WindowsInterfaceTelemetryCollector(
        api,
        platform_name="win32",
        min_poll_interval_seconds=0,
        monotonic_clock=lambda: monotonic[0],
    )

    baseline = collector.poll_once()
    monotonic[0] = 2.0
    failed = collector.poll_once()
    assert not failed.complete
    assert failed.samples == ()
    assert failed.status.last_successful_poll_at == baseline.status.last_successful_poll_at
    assert failed.status.last_poll_at is not None

    monotonic[0] = 5.0
    recovered = collector.poll_once()
    sample = recovered.samples[0]
    assert sample.measurement_status == "measured"
    assert sample.interval_seconds == 5.0
    assert sample.interval_delta.in_octets == 300
    assert sample.in_octets_per_second == 60


def test_disappeared_interface_reappears_as_baseline_not_a_spurious_delta():
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable((interface_record(in_octets=100),)),
        InterfaceCounterTable(()),
        InterfaceCounterTable((interface_record(in_octets=5000),)),
    )
    collector = WindowsInterfaceTelemetryCollector(
        api, platform_name="win32", min_poll_interval_seconds=0
    )

    assert collector.poll_once().samples[0].measurement_status == "baseline"
    disappeared = collector.poll_once()
    assert disappeared.complete
    assert disappeared.samples == ()
    reappeared = collector.poll_once().samples[0]
    assert reappeared.measurement_status == "baseline"
    assert reappeared.interval_delta is None
    assert reappeared.in_octets_per_second is None


def test_unsupported_platform_does_not_call_the_counter_api():
    api = FakeInterfaceCounterApi(InterfaceCounterTable((interface_record(),)))
    collector = WindowsInterfaceTelemetryCollector(api, platform_name="linux")

    result = collector.poll_once()

    assert not result.complete
    assert result.status.collector_state == "unsupported_platform"
    assert result.status.permission_status == "not_applicable"
    assert result.status.poll_count == 0
    assert api.calls == 0


def test_collector_remains_not_started_until_explicitly_polled():
    api = FakeInterfaceCounterApi(InterfaceCounterTable((interface_record(),)))
    collector = WindowsInterfaceTelemetryCollector(api, platform_name="win32")

    status = collector.get_status()

    assert status.collector_state == "not_started"
    assert status.poll_count == 0
    assert status.last_poll_at is None
    assert status.last_successful_poll_at is None
    assert api.calls == 0


def test_poll_rate_and_interface_state_are_bounded_and_stop_cleans_up():
    api = FakeInterfaceCounterApi(
        InterfaceCounterTable((interface_record(),)),
        InterfaceCounterTable(
            (interface_record(guid=GUID_B, index=13),),
            complete=False,
        ),
    )
    monotonic = [0.0]
    collector = WindowsInterfaceTelemetryCollector(
        api,
        platform_name="win32",
        max_interfaces=1,
        min_poll_interval_seconds=1.0,
        monotonic_clock=lambda: monotonic[0],
    )
    collector.poll_once()
    with pytest.raises(TelemetryPollIntervalError):
        collector.poll_once()
    assert api.calls == 1

    monotonic[0] = 1.0
    limited = collector.poll_once()
    assert not limited.complete
    assert limited.status.dropped_interface_count == 1
    assert len(collector._previous) == 1

    stopped = collector.stop()
    assert stopped.collector_state == "stopped"
    assert len(collector._previous) == 0
    with pytest.raises(TelemetryCollectorStoppedError):
        collector.poll_once()


def test_non_finite_sampling_interval_is_rejected():
    with pytest.raises(ValueError):
        WindowsInterfaceTelemetryCollector(
            FakeInterfaceCounterApi(),
            platform_name="win32",
            min_poll_interval_seconds=float("inf"),
        )


def test_samples_remain_separate_from_packet_flow_features():
    sample = WindowsInterfaceTelemetryCollector(
        FakeInterfaceCounterApi(InterfaceCounterTable((interface_record(),))),
        platform_name="win32",
        min_poll_interval_seconds=0,
    ).poll_once().samples[0]

    assert sample.source_type == SOURCE
    assert sample.measurement_type == "per_interface_counter_delta"
    assert not hasattr(sample, "source_ip")
    assert not hasattr(sample, "packet_length_mean")
    assert sample.interval_delta is None
