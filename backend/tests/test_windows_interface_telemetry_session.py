import time

import pytest

from app.services.windows_interface_telemetry import (
    COUNTER_FIELDS,
    InterfaceCounterApiError,
    InterfaceCounterRecord,
    InterfaceCounterTable,
    InterfaceCounterValues,
)
from app.services.windows_interface_telemetry_session import (
    TelemetrySessionError,
    WindowsInterfaceTelemetrySession,
)


GUID = "00112233-4455-6677-8899-aabbccddeeff"


def record(*, guid=GUID, alias="Ethernet", status=1, **overrides):
    counters = {field: 0 for field in COUNTER_FIELDS}
    counters.update(overrides)
    return InterfaceCounterRecord(
        interface_guid=guid,
        interface_index=7,
        alias=alias,
        oper_status=status,
        counters=InterfaceCounterValues(**counters),
    )


class SequenceApi:
    def __init__(self, responses):
        self.responses = list(responses)

    def get_interface_counters(self):
        if not self.responses:
            return InterfaceCounterTable(())
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def wait_for(predicate, timeout=2.5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    pytest.fail("Timed out waiting for the telemetry worker.")


def session(api, *, platform_name="win32", poll_interval=1.0):
    return WindowsInterfaceTelemetrySession(
        api_factory=lambda: api,
        platform_name=platform_name,
        poll_interval_seconds=poll_interval,
    )


def test_interface_listing_uses_opaque_ids_and_redacts_address_like_aliases():
    api = SequenceApi(
        [
            InterfaceCounterTable(
                (
                    record(alias="Private adapter 192.168.10.3"),
                    record(
                        guid="10112233-4455-6677-8899-aabbccddeeff",
                        alias="Ethernet (office)",
                        status=2,
                    ),
                    record(
                        guid="20112233-4455-6677-8899-aabbccddeeff",
                        alias="2001:db8::1",
                    ),
                    record(
                        guid="30112233-4455-6677-8899-aabbccddeeff",
                        alias="AABB.CCDD.EEFF",
                    ),
                )
            )
        ]
    )
    manager = session(api)

    result = manager.list_interfaces()

    assert result["status"] == "available"
    assert len(result["interfaces"]) == 4
    first, second, third, fourth = result["interfaces"]
    assert first["label"] == "Windows network interface 1"
    assert first["selectable"] is True
    assert second["label"] == "Ethernet (office)"
    assert second["selectable"] is False
    assert third["label"] == "Windows network interface 3"
    assert fourth["label"] == "Windows network interface 4"
    for item in result["interfaces"]:
        assert len(item["interface_id"]) >= 20
        assert GUID not in item["interface_id"]
        assert "guid" not in item
        assert "mac" not in item
        assert "ip" not in item


def test_start_is_explicit_allows_one_session_and_stop_cleans_it_up():
    table = InterfaceCounterTable((record(),))
    api = SequenceApi([table, table, table])
    manager = session(api)
    interface_id = manager.list_interfaces()["interfaces"][0]["interface_id"]

    started = manager.start(interface_id)
    assert started["session_state"] in {"starting", "running"}
    assert started["session_active"] is True
    assert started["latest_measurement"] is None

    wait_for(lambda: manager.latest()["poll_count"] >= 1)
    baseline = manager.latest()
    assert baseline["latest_measurement"]["measurement_status"] == "baseline"
    assert baseline["latest_measurement"]["incoming_bytes_per_second"] is None

    with pytest.raises(TelemetrySessionError) as error:
        manager.start(interface_id)
    assert error.value.status_code == 409
    assert error.value.error_code == "session_already_active"

    stopped = manager.stop()
    assert stopped["session_state"] == "stopped"
    assert stopped["session_active"] is False
    assert stopped["latest_measurement"] is None


def test_unavailable_interface_cannot_be_started():
    api = SequenceApi(
        [
            InterfaceCounterTable((record(status=2),)),
            InterfaceCounterTable((record(status=2),)),
        ]
    )
    manager = session(api)
    interface_id = manager.list_interfaces()["interfaces"][0]["interface_id"]

    with pytest.raises(TelemetrySessionError) as error:
        manager.start(interface_id)

    assert error.value.status_code == 409
    assert error.value.error_code == "interface_not_up"
    assert manager.latest()["session_active"] is False


def test_stale_interface_selection_is_removed_and_can_be_refreshed():
    table = InterfaceCounterTable((record(),))
    api = SequenceApi(
        [
            table,
            InterfaceCounterTable(()),
            table,
            table,
        ]
    )
    manager = session(api)
    old_id = manager.list_interfaces()["interfaces"][0]["interface_id"]

    with pytest.raises(TelemetrySessionError) as error:
        manager.start(old_id)
    assert error.value.error_code == "interface_missing"

    new_id = manager.list_interfaces()["interfaces"][0]["interface_id"]
    assert new_id != old_id
    started = manager.start(new_id)
    assert started["session_active"] is True
    assert manager.stop()["session_state"] == "stopped"


def test_missing_interface_does_not_report_old_measurements_as_current():
    api = SequenceApi(
        [
            InterfaceCounterTable((record(),)),
            InterfaceCounterTable((record(),)),
            InterfaceCounterTable(()),
        ]
    )
    manager = session(api)
    interface_id = manager.list_interfaces()["interfaces"][0]["interface_id"]

    manager.start(interface_id)
    missing = wait_for(
        lambda: (
            state
            if (state := manager.latest())["error_code"] == "interface_missing"
            else None
        )
    )
    assert missing["session_state"] == "degraded"
    assert missing["selected_interface_available"] is False
    assert missing["latest_measurement"] is None
    assert manager.stop()["session_state"] == "stopped"


def test_interface_disconnect_during_session_makes_rates_unavailable():
    api = SequenceApi(
        [
            InterfaceCounterTable((record(),)),
            InterfaceCounterTable((record(),)),
            InterfaceCounterTable((record(status=2, in_octets=1000),)),
        ]
    )
    manager = session(api)
    interface_id = manager.list_interfaces()["interfaces"][0]["interface_id"]

    manager.start(interface_id)
    disconnected = wait_for(
        lambda: (
            state
            if (state := manager.latest())["error_code"] == "interface_not_up"
            else None
        )
    )

    assert disconnected["session_state"] == "degraded"
    assert disconnected["selected_interface_status"] == "down"
    assert disconnected["latest_measurement"] is None
    assert manager.stop()["session_state"] == "stopped"


def test_poll_failure_is_sanitized_then_session_recovers():
    api = SequenceApi(
        [
            InterfaceCounterTable((record(),)),
            InterfaceCounterTable((record(),)),
            InterfaceCounterTable(
                (
                    record(
                        in_octets=100,
                        in_unicast_packets=4,
                        out_octets=10,
                        out_unicast_packets=2,
                    ),
                )
            ),
            InterfaceCounterApiError("GetIfTable2", 5),
            InterfaceCounterTable(
                (
                    record(
                        in_octets=400,
                        in_unicast_packets=10,
                        out_octets=30,
                        out_unicast_packets=6,
                    ),
                )
            ),
        ]
    )
    manager = session(api)
    interface_id = manager.list_interfaces()["interfaces"][0]["interface_id"]
    manager.start(interface_id)

    failed = wait_for(
        lambda: (
            state
            if (state := manager.latest())["error_code"] == "access_denied"
            else None
        )
    )
    assert failed["session_state"] == "degraded"
    assert failed["latest_measurement"] is None
    assert "GetIfTable2" not in (failed["message"] or "")

    recovered = wait_for(
        lambda: (
            state
            if (state := manager.latest())["latest_measurement"]
            and state["latest_measurement"]["measurement_status"] == "measured"
            else None
        )
    )
    measurement = recovered["latest_measurement"]
    assert measurement["incoming_bytes_per_second"] == pytest.approx(
        300 / measurement["interval_seconds"]
    )
    assert measurement["incoming_packets_per_second"] == pytest.approx(
        6 / measurement["interval_seconds"]
    )
    assert measurement["outgoing_packets_per_second"] == pytest.approx(
        4 / measurement["interval_seconds"]
    )
    assert recovered["session_state"] == "running"
    assert manager.stop()["session_state"] == "stopped"


def test_unsupported_platform_never_calls_windows_api():
    def unexpected_api():
        raise AssertionError("Windows API must not be initialized.")

    manager = WindowsInterfaceTelemetrySession(
        api_factory=unexpected_api,
        platform_name="linux",
    )

    assert manager.list_interfaces()["status"] == "unsupported"
    result = manager.start("not-a-real-id")
    assert result["session_state"] == "unsupported"
    assert result["session_active"] is False


def test_poll_interval_cannot_be_configured_below_one_second():
    with pytest.raises(ValueError):
        WindowsInterfaceTelemetrySession(
            api_factory=lambda: SequenceApi([]),
            platform_name="win32",
            poll_interval_seconds=0.1,
        )
