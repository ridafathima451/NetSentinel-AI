"""Read-only, per-interface cumulative network counters for Windows."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import math
import os
import sys
import threading
import time
from typing import Callable, Protocol
import uuid


WINDOWS_INTERFACE_COUNTERS_SOURCE = "windows_interface_counters"
MAX_WINDOWS_INTERFACES = 256
DEFAULT_MIN_POLL_INTERVAL_SECONDS = 1.0
MAX_COUNTER_VALUE = (1 << 64) - 1
ERROR_ACCESS_DENIED = 5
ERROR_SUCCESS = 0
IF_OPER_STATUS_NAMES = {
    1: "up",
    2: "down",
    3: "testing",
    4: "unknown",
    5: "dormant",
    6: "not_present",
    7: "lower_layer_down",
}


class InterfaceCounterApiError(OSError):
    def __init__(self, operation: str, code: int | str):
        self.operation = operation
        self.code = code
        super().__init__(f"{operation} failed ({code}).")


class InterfaceCounterDataError(ValueError):
    pass


class TelemetryPollIntervalError(RuntimeError):
    pass


class TelemetryCollectorStoppedError(RuntimeError):
    pass


@dataclass(frozen=True)
class InterfaceCounterValues:
    in_octets: int
    in_unicast_packets: int
    in_non_unicast_packets: int
    in_discards: int
    in_errors: int
    in_unknown_protocols: int
    out_octets: int
    out_unicast_packets: int
    out_non_unicast_packets: int
    out_discards: int
    out_errors: int


COUNTER_FIELDS = tuple(InterfaceCounterValues.__dataclass_fields__)


@dataclass(frozen=True)
class InterfaceCounterRecord:
    interface_guid: str
    interface_index: int
    alias: str | None
    oper_status: int
    counters: InterfaceCounterValues
    source_type: str = WINDOWS_INTERFACE_COUNTERS_SOURCE


@dataclass(frozen=True)
class InterfaceCounterTable:
    records: tuple[InterfaceCounterRecord, ...]
    complete: bool = True
    dropped_count: int = 0


@dataclass(frozen=True)
class InterfaceTrafficSample:
    source_type: str
    measurement_type: str
    interface_guid: str
    interface_index: int
    interface_alias: str | None
    interface_oper_status: str
    observed_at: datetime
    interval_seconds: float | None
    measurement_status: str
    cumulative: InterfaceCounterValues
    interval_delta: InterfaceCounterValues | None
    in_octets_per_second: float | None
    out_octets_per_second: float | None


@dataclass(frozen=True)
class InterfaceTelemetryStatus:
    source_type: str
    collector_state: str
    platform_supported: bool
    api_available: bool
    permission_status: str
    last_poll_at: datetime | None
    last_successful_poll_at: datetime | None
    poll_count: int
    poll_error_count: int
    interface_count: int
    invalid_interface_count: int
    duplicate_interface_count: int
    dropped_interface_count: int
    snapshot_complete: bool
    error_code: str | None
    reason: str | None


@dataclass(frozen=True)
class InterfaceTelemetryPollResult:
    samples: tuple[InterfaceTrafficSample, ...]
    complete: bool
    status: InterfaceTelemetryStatus


class InterfaceCounterApi(Protocol):
    def get_interface_counters(self) -> InterfaceCounterTable: ...


class _MibIfRow2(ctypes.Structure):
    _fields_ = [
        ("interface_luid", ctypes.c_uint64),
        ("interface_index", ctypes.c_uint32),
        ("interface_guid", ctypes.c_ubyte * 16),
        ("alias", ctypes.c_uint16 * 257),
        ("description", ctypes.c_uint16 * 257),
        ("physical_address_length", ctypes.c_uint32),
        ("physical_address", ctypes.c_ubyte * 32),
        ("permanent_physical_address", ctypes.c_ubyte * 32),
        ("mtu", ctypes.c_uint32),
        ("interface_type", ctypes.c_uint32),
        ("tunnel_type", ctypes.c_uint32),
        ("media_type", ctypes.c_uint32),
        ("physical_medium_type", ctypes.c_uint32),
        ("access_type", ctypes.c_uint32),
        ("direction_type", ctypes.c_uint32),
        ("hardware_interface", ctypes.c_ubyte, 1),
        ("filter_interface", ctypes.c_ubyte, 1),
        ("connector_present", ctypes.c_ubyte, 1),
        ("not_authenticated", ctypes.c_ubyte, 1),
        ("not_media_connected", ctypes.c_ubyte, 1),
        ("paused", ctypes.c_ubyte, 1),
        ("low_power", ctypes.c_ubyte, 1),
        ("endpoint_interface", ctypes.c_ubyte, 1),
        ("oper_status", ctypes.c_uint32),
        ("admin_status", ctypes.c_uint32),
        ("media_connect_state", ctypes.c_uint32),
        ("network_guid", ctypes.c_ubyte * 16),
        ("connection_type", ctypes.c_uint32),
        ("transmit_link_speed", ctypes.c_uint64),
        ("receive_link_speed", ctypes.c_uint64),
        ("in_octets", ctypes.c_uint64),
        ("in_unicast_packets", ctypes.c_uint64),
        ("in_non_unicast_packets", ctypes.c_uint64),
        ("in_discards", ctypes.c_uint64),
        ("in_errors", ctypes.c_uint64),
        ("in_unknown_protocols", ctypes.c_uint64),
        ("in_unicast_octets", ctypes.c_uint64),
        ("in_multicast_octets", ctypes.c_uint64),
        ("in_broadcast_octets", ctypes.c_uint64),
        ("out_octets", ctypes.c_uint64),
        ("out_unicast_packets", ctypes.c_uint64),
        ("out_non_unicast_packets", ctypes.c_uint64),
        ("out_discards", ctypes.c_uint64),
        ("out_errors", ctypes.c_uint64),
        ("out_unicast_octets", ctypes.c_uint64),
        ("out_multicast_octets", ctypes.c_uint64),
        ("out_broadcast_octets", ctypes.c_uint64),
        ("out_queue_length", ctypes.c_uint64),
    ]


class _MibIfTable2(ctypes.Structure):
    _fields_ = [
        ("num_entries", ctypes.c_uint32),
        ("table", _MibIfRow2 * 1),
    ]


class WindowsInterfaceCounterApi:
    """Reads GetIfTable2 counters and always frees its OS-allocated table."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("Windows IP Helper APIs are available only on Windows.")
        if (
            ctypes.sizeof(_MibIfRow2) != 1352
            or _MibIfTable2.table.offset != 8
        ):
            raise OSError("The Windows MIB_IF_ROW2 layout is incompatible.")
        try:
            iphlpapi = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)
            self._get_if_table = iphlpapi.GetIfTable2
            self._free_mib_table = iphlpapi.FreeMibTable
        except (AttributeError, OSError) as exc:
            raise InterfaceCounterApiError(
                "Load IP Helper APIs", "api_unavailable"
            ) from exc
        self._iphlpapi = iphlpapi
        self._get_if_table.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        self._get_if_table.restype = ctypes.c_uint32
        self._free_mib_table.argtypes = [ctypes.c_void_p]
        self._free_mib_table.restype = None

    def get_interface_counters(self) -> InterfaceCounterTable:
        table_pointer = ctypes.c_void_p()
        result = self._get_if_table(ctypes.byref(table_pointer))
        if result != ERROR_SUCCESS:
            raise InterfaceCounterApiError("GetIfTable2", int(result))
        if not table_pointer.value:
            raise InterfaceCounterApiError("GetIfTable2", "empty_table_pointer")
        try:
            return self._parse_table(table_pointer.value, MAX_WINDOWS_INTERFACES)
        finally:
            self._free_mib_table(table_pointer)

    @staticmethod
    def _parse_table(
        table_address: int,
        max_interfaces: int,
    ) -> InterfaceCounterTable:
        if max_interfaces < 1:
            raise ValueError("The interface table limit must be positive.")
        count = _MibIfTable2.from_address(table_address).num_entries
        used_count = min(count, max_interfaces)
        rows_address = table_address + _MibIfTable2.table.offset
        row_size = ctypes.sizeof(_MibIfRow2)
        records: list[InterfaceCounterRecord] = []
        invalid_count = 0
        for index in range(used_count):
            row = ctypes.cast(
                rows_address + index * row_size,
                ctypes.POINTER(_MibIfRow2),
            ).contents
            try:
                records.append(WindowsInterfaceCounterApi._decode_row(row))
            except (ValueError, TypeError, OverflowError):
                invalid_count += 1

        omitted = count - used_count
        return InterfaceCounterTable(
            records=tuple(records),
            complete=omitted == 0 and invalid_count == 0,
            dropped_count=omitted,
        )

    @staticmethod
    def _decode_row(row: _MibIfRow2) -> InterfaceCounterRecord:
        if row.interface_index < 1:
            raise ValueError("Invalid interface index.")
        if row.oper_status not in IF_OPER_STATUS_NAMES:
            raise ValueError("Invalid interface operational state.")
        alias_bytes = bytes(row.alias)
        alias = alias_bytes.decode("utf-16-le", errors="strict").split("\x00", 1)[0]
        guid = str(uuid.UUID(bytes_le=bytes(row.interface_guid)))
        counters = InterfaceCounterValues(
            in_octets=int(row.in_octets),
            in_unicast_packets=int(row.in_unicast_packets),
            in_non_unicast_packets=int(row.in_non_unicast_packets),
            in_discards=int(row.in_discards),
            in_errors=int(row.in_errors),
            in_unknown_protocols=int(row.in_unknown_protocols),
            out_octets=int(row.out_octets),
            out_unicast_packets=int(row.out_unicast_packets),
            out_non_unicast_packets=int(row.out_non_unicast_packets),
            out_discards=int(row.out_discards),
            out_errors=int(row.out_errors),
        )
        return InterfaceCounterRecord(
            interface_guid=guid,
            interface_index=int(row.interface_index),
            alias=alias or None,
            oper_status=int(row.oper_status),
            counters=counters,
        )


class WindowsInterfaceTelemetryCollector:
    """Manually polled, bounded interface-counter deltas; no worker is created."""

    def __init__(
        self,
        api: InterfaceCounterApi | None = None,
        *,
        platform_name: str | None = None,
        max_interfaces: int = MAX_WINDOWS_INTERFACES,
        min_poll_interval_seconds: float = DEFAULT_MIN_POLL_INTERVAL_SECONDS,
        monotonic_clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if type(max_interfaces) is not int or max_interfaces < 1:
            raise ValueError("The interface state limit must be positive.")
        if (
            not isinstance(min_poll_interval_seconds, (int, float))
            or not math.isfinite(min_poll_interval_seconds)
            or min_poll_interval_seconds < 0
        ):
            raise ValueError("Minimum poll interval cannot be negative.")
        self.max_interfaces = max_interfaces
        self.min_poll_interval_seconds = min_poll_interval_seconds
        self._monotonic_clock = monotonic_clock
        self._utc_clock = utc_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._platform_supported = (platform_name or sys.platform) == "win32"
        self._api = api
        self._previous: dict[str, tuple[InterfaceCounterRecord, float]] = {}
        self._state = "not_started"
        self._api_available = False
        self._permission_status = (
            "not_checked" if self._platform_supported else "not_applicable"
        )
        self._last_poll_at: datetime | None = None
        self._last_successful_poll_at: datetime | None = None
        self._last_poll_monotonic: float | None = None
        self._poll_count = 0
        self._poll_error_count = 0
        self._interface_count = 0
        self._invalid_interface_count = 0
        self._duplicate_interface_count = 0
        self._dropped_interface_count = 0
        self._snapshot_complete = False
        self._error_code: str | None = None
        self._reason: str | None = "No interface counter poll has been requested."

        if not self._platform_supported:
            self._state = "unsupported_platform"
            self._reason = "Windows IP Helper interface counters are unavailable on this platform."
        elif self._api is None:
            try:
                self._api = WindowsInterfaceCounterApi()
                self._api_available = True
                self._reason = None
            except OSError:
                self._state = "unavailable"
                self._permission_status = "unavailable"
                self._reason = "The Windows interface counter API could not be initialized."
        else:
            self._api_available = True
            self._reason = None

    def poll_once(self) -> InterfaceTelemetryPollResult:
        with self._lock:
            if self._state == "stopped":
                raise TelemetryCollectorStoppedError(
                    "Windows interface telemetry collector is stopped."
                )
            if not self._platform_supported or not self._api_available or self._api is None:
                return InterfaceTelemetryPollResult(
                    samples=(),
                    complete=False,
                    status=self._status_locked(),
                )

            poll_started = self._monotonic_clock()
            if (
                self._last_poll_monotonic is not None
                and poll_started - self._last_poll_monotonic
                < self.min_poll_interval_seconds
            ):
                raise TelemetryPollIntervalError(
                    "Minimum interface telemetry poll interval not reached."
                )
            self._last_poll_monotonic = poll_started
            self._poll_count += 1
            attempted_at = self._utc_clock()
            if attempted_at.tzinfo is None or attempted_at.utcoffset() is None:
                raise ValueError("Telemetry clock must return a timezone-aware time.")
            self._last_poll_at = attempted_at.astimezone(timezone.utc)

            try:
                table = self._api.get_interface_counters()
            except OSError as exc:
                self._poll_error_count += 1
                self._state = "unavailable"
                self._snapshot_complete = False
                self._permission_status = (
                    "denied"
                    if isinstance(exc, PermissionError)
                    or getattr(exc, "code", None) == ERROR_ACCESS_DENIED
                    else "unknown"
                )
                self._error_code = self._safe_error_code(exc)
                self._reason = (
                    "Permission was denied while reading interface counters."
                    if self._permission_status == "denied"
                    else "Windows interface counters could not be read."
                )
                return InterfaceTelemetryPollResult(
                    samples=(),
                    complete=False,
                    status=self._status_locked(),
                )

            observed_at = self._utc_clock()
            if observed_at.tzinfo is None or observed_at.utcoffset() is None:
                raise ValueError("Telemetry clock must return a timezone-aware time.")
            observed_at = observed_at.astimezone(timezone.utc)
            observed_monotonic = self._monotonic_clock()
            if (
                not isinstance(table, InterfaceCounterTable)
                or type(table.complete) is not bool
                or type(table.dropped_count) is not int
                or table.dropped_count < 0
                or not isinstance(table.records, (tuple, list))
            ):
                self._poll_error_count += 1
                self._state = "degraded"
                self._snapshot_complete = False
                self._permission_status = "allowed"
                self._error_code = "invalid_response"
                self._reason = "Windows interface counter data was malformed."
                return InterfaceTelemetryPollResult(
                    samples=(),
                    complete=False,
                    status=self._status_locked(),
                )

            records = table.records[: self.max_interfaces]
            dropped_count = max(0, table.dropped_count)
            if len(table.records) > self.max_interfaces:
                dropped_count += len(table.records) - self.max_interfaces

            current: dict[str, InterfaceCounterRecord] = {}
            invalid_count = 0
            duplicate_count = 0
            for record in records:
                try:
                    self._validate_record(record)
                except InterfaceCounterDataError:
                    invalid_count += 1
                    continue
                identity = str(uuid.UUID(record.interface_guid))
                if identity in current:
                    duplicate_count += 1
                    continue
                current[identity] = record

            complete = (
                table.complete
                and dropped_count == 0
                and invalid_count == 0
                and duplicate_count == 0
            )
            if complete:
                for identity in tuple(self._previous):
                    if identity not in current:
                        del self._previous[identity]
            else:
                bounded_current: dict[str, InterfaceCounterRecord] = {}
                for identity, record in current.items():
                    if (
                        identity not in self._previous
                        and len(self._previous) >= self.max_interfaces
                    ):
                        dropped_count += 1
                        complete = False
                        continue
                    bounded_current[identity] = record
                current = bounded_current

            samples = tuple(
                self._make_sample(identity, record, observed_at, observed_monotonic)
                for identity, record in current.items()
            )

            self._interface_count = len(current)
            self._invalid_interface_count = invalid_count
            self._duplicate_interface_count = duplicate_count
            self._dropped_interface_count = dropped_count
            self._snapshot_complete = complete
            self._last_poll_at = observed_at
            if complete:
                self._last_successful_poll_at = observed_at
            self._permission_status = "allowed"
            self._error_code = (
                "incomplete_snapshot" if not complete else None
            )
            if complete:
                self._state = "ready"
                self._reason = None
            else:
                self._state = "degraded"
                self._poll_error_count += 1
                self._reason = (
                    "Some interface counter rows were invalid, duplicated, "
                    "or omitted."
                )

            return InterfaceTelemetryPollResult(
                samples=samples,
                complete=complete,
                status=self._status_locked(),
            )

    def _make_sample(
        self,
        identity: str,
        record: InterfaceCounterRecord,
        observed_at: datetime,
        observed_monotonic: float,
    ) -> InterfaceTrafficSample:
        previous = self._previous.get(identity)
        measurement_status = "baseline"
        interval_seconds: float | None = None
        interval_delta: InterfaceCounterValues | None = None
        in_rate: float | None = None
        out_rate: float | None = None

        if previous is not None:
            previous_record, previous_monotonic = previous
            interval_seconds = observed_monotonic - previous_monotonic
            if interval_seconds <= 0:
                interval_seconds = None
                measurement_status = "interval_unavailable"
            else:
                decreases = any(
                    getattr(record.counters, name)
                    < getattr(previous_record.counters, name)
                    for name in COUNTER_FIELDS
                )
                if decreases:
                    measurement_status = "counter_reset_or_wrap"
                else:
                    interval_delta = InterfaceCounterValues(
                        **{
                            name: (
                                getattr(record.counters, name)
                                - getattr(previous_record.counters, name)
                            )
                            for name in COUNTER_FIELDS
                        }
                    )
                    in_rate = interval_delta.in_octets / interval_seconds
                    out_rate = interval_delta.out_octets / interval_seconds
                    measurement_status = "measured"

        self._previous[identity] = (record, observed_monotonic)
        return InterfaceTrafficSample(
            source_type=WINDOWS_INTERFACE_COUNTERS_SOURCE,
            measurement_type="per_interface_counter_delta",
            interface_guid=identity,
            interface_index=record.interface_index,
            interface_alias=record.alias,
            interface_oper_status=IF_OPER_STATUS_NAMES[record.oper_status],
            observed_at=observed_at,
            interval_seconds=interval_seconds,
            measurement_status=measurement_status,
            cumulative=record.counters,
            interval_delta=interval_delta,
            in_octets_per_second=in_rate,
            out_octets_per_second=out_rate,
        )

    @staticmethod
    def _validate_record(record: InterfaceCounterRecord) -> None:
        if not isinstance(record, InterfaceCounterRecord):
            raise InterfaceCounterDataError("Unexpected interface record type.")
        if (
            type(record.interface_index) is not int
            or record.interface_index < 1
            or type(record.oper_status) is not int
            or record.oper_status not in IF_OPER_STATUS_NAMES
            or record.source_type != WINDOWS_INTERFACE_COUNTERS_SOURCE
            or (record.alias is not None and type(record.alias) is not str)
            or not isinstance(record.counters, InterfaceCounterValues)
        ):
            raise InterfaceCounterDataError("Malformed interface metadata.")
        try:
            identity = uuid.UUID(record.interface_guid)
        except (ValueError, TypeError, AttributeError) as exc:
            raise InterfaceCounterDataError("Malformed interface identity.") from exc
        if str(identity) != record.interface_guid.lower():
            raise InterfaceCounterDataError("Interface identity is not canonical.")
        for name in COUNTER_FIELDS:
            value = getattr(record.counters, name)
            if type(value) is not int or not 0 <= value <= MAX_COUNTER_VALUE:
                raise InterfaceCounterDataError("Invalid cumulative counter value.")

    @staticmethod
    def _safe_error_code(error: OSError) -> str:
        code = getattr(error, "code", None)
        if isinstance(error, PermissionError) or code == ERROR_ACCESS_DENIED:
            return "access_denied"
        if isinstance(code, int):
            return f"windows_error_{code}"
        if isinstance(code, str):
            return code
        return "os_error"

    def stop(self) -> InterfaceTelemetryStatus:
        with self._lock:
            self._previous.clear()
            self._state = "stopped"
            self._reason = "Windows interface telemetry collector was stopped."
            return self._status_locked()

    def get_status(self) -> InterfaceTelemetryStatus:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> InterfaceTelemetryStatus:
        return InterfaceTelemetryStatus(
            source_type=WINDOWS_INTERFACE_COUNTERS_SOURCE,
            collector_state=self._state,
            platform_supported=self._platform_supported,
            api_available=self._api_available,
            permission_status=self._permission_status,
            last_poll_at=self._last_poll_at,
            last_successful_poll_at=self._last_successful_poll_at,
            poll_count=self._poll_count,
            poll_error_count=self._poll_error_count,
            interface_count=self._interface_count,
            invalid_interface_count=self._invalid_interface_count,
            duplicate_interface_count=self._duplicate_interface_count,
            dropped_interface_count=self._dropped_interface_count,
            snapshot_complete=self._snapshot_complete,
            error_code=self._error_code,
            reason=self._reason,
        )
