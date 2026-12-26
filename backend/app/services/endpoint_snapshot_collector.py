"""Least-privilege TCP/UDP endpoint snapshots using documented Windows APIs."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import ipaddress
import math
import os
import socket
import struct
import sys
import threading
import time
from typing import Callable, Mapping, Protocol


ENDPOINT_SNAPSHOT_SOURCE = "endpoint_snapshot"
AF_INET = 2
AF_INET6 = 23
TCP_TABLE_OWNER_PID_ALL = 5
UDP_TABLE_OWNER_PID = 1
ERROR_SUCCESS = 0
ERROR_INSUFFICIENT_BUFFER = 122
ERROR_ACCESS_DENIED = 5
ERROR_NOT_SUPPORTED = 50
MAX_NATIVE_TABLE_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_ENTRIES_PER_TABLE = 5000
DEFAULT_MIN_POLL_INTERVAL_SECONDS = 1.0
TCP_STATE_LISTEN = 2


class EndpointApiError(OSError):
    def __init__(self, operation: str, code: int | str):
        self.operation = operation
        self.code = code
        super().__init__(f"{operation} failed ({code}).")


class EndpointDataError(ValueError):
    pass


class CollectorStoppedError(RuntimeError):
    pass


class PollIntervalError(RuntimeError):
    pass


class EndpointChangeType(str, Enum):
    NEW = "new"
    CHANGED = "changed"
    DISAPPEARED = "disappeared"


@dataclass(frozen=True)
class EndpointRecord:
    protocol: str
    address_family: int
    process_id: int | None
    local_address: str
    local_port: int
    remote_address: str | None = None
    remote_port: int | None = None
    tcp_state: int | None = None
    local_scope_id: int | None = None
    remote_scope_id: int | None = None
    source_type: str = ENDPOINT_SNAPSHOT_SOURCE


@dataclass(frozen=True)
class EndpointTableData:
    records: tuple[EndpointRecord, ...]
    complete: bool = True
    dropped_count: int = 0


@dataclass(frozen=True)
class EndpointChange:
    change_type: EndpointChangeType
    protocol: str
    before: EndpointRecord | None
    after: EndpointRecord | None
    source_type: str = ENDPOINT_SNAPSHOT_SOURCE


@dataclass(frozen=True)
class EndpointCollectorStatus:
    source_type: str
    collector_state: str
    platform_supported: bool
    last_poll_at: datetime | None
    last_successful_poll_at: datetime | None
    poll_count: int
    poll_error_count: int
    invalid_record_count: int
    duplicate_record_count: int
    dropped_record_count: int
    tcp_endpoint_count: int
    udp_endpoint_count: int
    snapshot_complete: bool
    source_errors: Mapping[str, str]
    reason: str | None


@dataclass(frozen=True)
class EndpointPollResult:
    changes: tuple[EndpointChange, ...]
    complete: bool
    status: EndpointCollectorStatus
    table_snapshots: Mapping[str, "EndpointTableSnapshot"] = field(default_factory=dict)


@dataclass(frozen=True)
class EndpointTableSnapshot:
    status: str
    endpoints: tuple[EndpointRecord, ...] = ()


class EndpointTableApi(Protocol):
    def get_tcp_table(self, address_family: int) -> EndpointTableData: ...

    def get_udp_table(self, address_family: int) -> EndpointTableData: ...


class _Tcp4Row(ctypes.Structure):
    _fields_ = [
        ("state", ctypes.c_uint32),
        ("local_address", ctypes.c_uint32),
        ("local_port", ctypes.c_uint32),
        ("remote_address", ctypes.c_uint32),
        ("remote_port", ctypes.c_uint32),
        ("process_id", ctypes.c_uint32),
    ]


class _Tcp6Row(ctypes.Structure):
    _fields_ = [
        ("local_address", ctypes.c_ubyte * 16),
        ("local_scope_id", ctypes.c_uint32),
        ("local_port", ctypes.c_uint32),
        ("remote_address", ctypes.c_ubyte * 16),
        ("remote_scope_id", ctypes.c_uint32),
        ("remote_port", ctypes.c_uint32),
        ("state", ctypes.c_uint32),
        ("process_id", ctypes.c_uint32),
    ]


class _Udp4Row(ctypes.Structure):
    _fields_ = [
        ("local_address", ctypes.c_uint32),
        ("local_port", ctypes.c_uint32),
        ("process_id", ctypes.c_uint32),
    ]


class _Udp6Row(ctypes.Structure):
    _fields_ = [
        ("local_address", ctypes.c_ubyte * 16),
        ("local_scope_id", ctypes.c_uint32),
        ("local_port", ctypes.c_uint32),
        ("process_id", ctypes.c_uint32),
    ]


class WindowsEndpointApi:
    """Thin IP Helper API wrapper; it starts no process, service, or trace."""

    def __init__(
        self,
        *,
        max_entries_per_table: int = DEFAULT_MAX_ENTRIES_PER_TABLE,
    ) -> None:
        if os.name != "nt":
            raise OSError("Windows IP Helper APIs are available only on Windows.")
        if type(max_entries_per_table) is not int or max_entries_per_table < 1:
            raise ValueError("The endpoint table limit must be positive.")
        self.max_entries_per_table = max_entries_per_table
        try:
            iphlpapi = ctypes.WinDLL("iphlpapi.dll", use_last_error=True)
            self._get_tcp_table = iphlpapi.GetExtendedTcpTable
            self._get_udp_table = iphlpapi.GetExtendedUdpTable
        except (AttributeError, OSError) as exc:
            raise EndpointApiError("Load IP Helper APIs", "api_unavailable") from exc
        self._iphlpapi = iphlpapi
        self._get_tcp_table.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        self._get_tcp_table.restype = ctypes.c_uint32
        self._get_udp_table.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_int,
            ctypes.c_uint32,
            ctypes.c_int,
            ctypes.c_uint32,
        ]
        self._get_udp_table.restype = ctypes.c_uint32

    def get_tcp_table(self, address_family: int) -> EndpointTableData:
        if address_family == 4:
            row_type = _Tcp4Row
            row_decoder = self._decode_tcp4
        elif address_family == 6:
            row_type = _Tcp6Row
            row_decoder = self._decode_tcp6
        else:
            raise ValueError("Unsupported IP address family.")
        return self._query_table(
            self._get_tcp_table,
            address_family,
            TCP_TABLE_OWNER_PID_ALL,
            row_type,
            row_decoder,
            "GetExtendedTcpTable",
        )

    def get_udp_table(self, address_family: int) -> EndpointTableData:
        if address_family == 4:
            row_type = _Udp4Row
            row_decoder = self._decode_udp4
        elif address_family == 6:
            row_type = _Udp6Row
            row_decoder = self._decode_udp6
        else:
            raise ValueError("Unsupported IP address family.")
        return self._query_table(
            self._get_udp_table,
            address_family,
            UDP_TABLE_OWNER_PID,
            row_type,
            row_decoder,
            "GetExtendedUdpTable",
        )

    def _query_table(
        self,
        function,
        address_family: int,
        table_class: int,
        row_type: type[ctypes.Structure],
        row_decoder: Callable[[ctypes.Structure], EndpointRecord],
        operation: str,
    ) -> EndpointTableData:
        windows_family = AF_INET if address_family == 4 else AF_INET6
        for _attempt in range(3):
            required_size = ctypes.c_uint32(0)
            status = function(
                None,
                ctypes.byref(required_size),
                1,
                windows_family,
                table_class,
                0,
            )
            if status not in (ERROR_SUCCESS, ERROR_INSUFFICIENT_BUFFER):
                raise EndpointApiError(operation, int(status))
            if required_size.value == 0:
                return EndpointTableData(records=())
            if required_size.value > MAX_NATIVE_TABLE_BYTES:
                raise EndpointApiError(operation, "table_buffer_limit")

            buffer = (ctypes.c_ubyte * required_size.value)()
            actual_size = ctypes.c_uint32(required_size.value)
            status = function(
                ctypes.cast(buffer, ctypes.c_void_p),
                ctypes.byref(actual_size),
                1,
                windows_family,
                table_class,
                0,
            )
            if status == ERROR_INSUFFICIENT_BUFFER:
                continue
            if status != ERROR_SUCCESS:
                raise EndpointApiError(operation, int(status))
            if actual_size.value > required_size.value or actual_size.value < 4:
                raise EndpointApiError(operation, "invalid_table_size")

            raw_table = bytes(buffer[: actual_size.value])
            return self._parse_table(
                raw_table, row_type, row_decoder, operation
            )
        raise EndpointApiError(operation, ERROR_INSUFFICIENT_BUFFER)

    def _parse_table(
        self,
        raw_table: bytes,
        row_type: type[ctypes.Structure],
        row_decoder: Callable[[ctypes.Structure], EndpointRecord],
        operation: str,
    ) -> EndpointTableData:
        if len(raw_table) < 4:
            raise EndpointApiError(operation, "truncated_table")
        count = struct.unpack_from("<I", raw_table)[0]
        row_size = ctypes.sizeof(row_type)
        if count > (len(raw_table) - 4) // row_size:
            raise EndpointApiError(operation, "truncated_table")

        used_count = min(count, self.max_entries_per_table)
        records = []
        for index in range(used_count):
            offset = 4 + index * row_size
            row = row_type.from_buffer_copy(raw_table, offset)
            try:
                records.append(row_decoder(row))
            except (ValueError, TypeError, OverflowError) as exc:
                raise EndpointApiError(operation, "malformed_row") from exc
        omitted = count - used_count
        return EndpointTableData(
            records=tuple(records),
            complete=omitted == 0,
            dropped_count=omitted,
        )

    @staticmethod
    def _ipv4(raw_address: int) -> str:
        return str(ipaddress.IPv4Address(struct.pack("<I", raw_address)))

    @staticmethod
    def _port(raw_port: int) -> int:
        return socket.ntohs(raw_port & 0xFFFF)

    @staticmethod
    def _scope_id(raw_scope_id: int) -> int:
        return int(raw_scope_id)

    @staticmethod
    def _process_id(raw_process_id: int) -> int:
        return int(raw_process_id)

    @classmethod
    def _decode_tcp4(cls, row: _Tcp4Row) -> EndpointRecord:
        is_listener = row.state == TCP_STATE_LISTEN
        return EndpointRecord(
            protocol="TCP",
            address_family=4,
            process_id=cls._process_id(row.process_id),
            local_address=cls._ipv4(row.local_address),
            local_port=cls._port(row.local_port),
            remote_address=None if is_listener else cls._ipv4(row.remote_address),
            remote_port=None if is_listener else cls._port(row.remote_port),
            tcp_state=int(row.state),
        )

    @classmethod
    def _decode_tcp6(cls, row: _Tcp6Row) -> EndpointRecord:
        is_listener = row.state == TCP_STATE_LISTEN
        return EndpointRecord(
            protocol="TCP",
            address_family=6,
            process_id=cls._process_id(row.process_id),
            local_address=str(ipaddress.IPv6Address(bytes(row.local_address))),
            local_port=cls._port(row.local_port),
            remote_address=(
                None
                if is_listener
                else str(ipaddress.IPv6Address(bytes(row.remote_address)))
            ),
            remote_port=None if is_listener else cls._port(row.remote_port),
            tcp_state=int(row.state),
            local_scope_id=cls._scope_id(row.local_scope_id),
            remote_scope_id=(
                None if is_listener else cls._scope_id(row.remote_scope_id)
            ),
        )

    @classmethod
    def _decode_udp4(cls, row: _Udp4Row) -> EndpointRecord:
        return EndpointRecord(
            protocol="UDP",
            address_family=4,
            process_id=cls._process_id(row.process_id),
            local_address=cls._ipv4(row.local_address),
            local_port=cls._port(row.local_port),
        )

    @classmethod
    def _decode_udp6(cls, row: _Udp6Row) -> EndpointRecord:
        return EndpointRecord(
            protocol="UDP",
            address_family=6,
            process_id=cls._process_id(row.process_id),
            local_address=str(ipaddress.IPv6Address(bytes(row.local_address))),
            local_port=cls._port(row.local_port),
            local_scope_id=cls._scope_id(row.local_scope_id),
        )


class EndpointSnapshotCollector:
    """Manually polled, bounded snapshot tracker; no background thread is spawned."""

    def __init__(
        self,
        api: EndpointTableApi | None = None,
        *,
        platform_name: str | None = None,
        max_entries_per_table: int = DEFAULT_MAX_ENTRIES_PER_TABLE,
        min_poll_interval_sec: float = DEFAULT_MIN_POLL_INTERVAL_SECONDS,
        monotonic_clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if type(max_entries_per_table) is not int or max_entries_per_table < 1:
            raise ValueError("The endpoint state limit must be positive.")
        if (
            not isinstance(min_poll_interval_sec, (int, float))
            or not math.isfinite(min_poll_interval_sec)
            or min_poll_interval_sec < 0
        ):
            raise ValueError("Minimum poll interval cannot be negative.")
        self.max_entries_per_table = max_entries_per_table
        self.min_poll_interval_sec = min_poll_interval_sec
        self._monotonic_clock = monotonic_clock
        self._utc_clock = utc_clock or (lambda: datetime.now(timezone.utc))
        self._lock = threading.RLock()
        self._previous: dict[str, dict[tuple[object, ...], EndpointRecord]] = {}
        self._platform_supported = (platform_name or sys.platform) == "win32"
        self._api = api
        self._state = "not_started"
        self._reason = "No endpoint snapshot has been requested."
        self._last_poll_at: datetime | None = None
        self._last_successful_poll_at: datetime | None = None
        self._last_poll_monotonic: float | None = None
        self._poll_count = 0
        self._poll_error_count = 0
        self._invalid_record_count = 0
        self._duplicate_record_count = 0
        self._dropped_record_count = 0
        self._snapshot_complete = False
        self._source_errors: dict[str, str] = {}

        if not self._platform_supported:
            self._state = "unsupported_platform"
            self._reason = "Windows IP Helper APIs are unavailable on this platform."
        elif self._api is None:
            try:
                self._api = WindowsEndpointApi(
                    max_entries_per_table=max_entries_per_table
                )
            except OSError:
                self._state = "unavailable"
                self._reason = "Windows IP Helper APIs could not be loaded."

    def poll_once(self) -> EndpointPollResult:
        with self._lock:
            if self._state == "stopped":
                raise CollectorStoppedError("Endpoint snapshot collector is stopped.")
            if self._state in {"unsupported_platform", "unavailable"}:
                table_status = (
                    "unsupported"
                    if self._state == "unsupported_platform"
                    else "unavailable"
                )
                return EndpointPollResult(
                    changes=(),
                    complete=False,
                    status=self._status_locked(),
                    table_snapshots={
                        source: EndpointTableSnapshot(table_status)
                        for source in (
                            "tcp_ipv4",
                            "tcp_ipv6",
                            "udp_ipv4",
                            "udp_ipv6",
                        )
                    },
                )
            if self._api is None:
                self._state = "unavailable"
                self._reason = "Windows IP Helper APIs are not initialized."
                return EndpointPollResult(
                    changes=(),
                    complete=False,
                    status=self._status_locked(),
                    table_snapshots={
                        source: EndpointTableSnapshot("unavailable")
                        for source in (
                            "tcp_ipv4",
                            "tcp_ipv6",
                            "udp_ipv4",
                            "udp_ipv6",
                        )
                    },
                )

            now_monotonic = self._monotonic_clock()
            if (
                self._last_poll_monotonic is not None
                and now_monotonic - self._last_poll_monotonic
                < self.min_poll_interval_sec
            ):
                raise PollIntervalError("Minimum endpoint polling interval not reached.")

            self._last_poll_monotonic = now_monotonic
            self._poll_count += 1
            poll_time = self._utc_clock()
            if poll_time.tzinfo is None or poll_time.utcoffset() is None:
                raise ValueError("Endpoint poll clock must return a timezone-aware time.")
            poll_time = poll_time.astimezone(timezone.utc)
            self._last_poll_at = poll_time

            changes: list[EndpointChange] = []
            errors: dict[str, str] = {}
            table_snapshots: dict[str, EndpointTableSnapshot] = {}
            success_count = 0
            cycle_complete = True
            table_requests = (
                ("tcp_ipv4", "TCP", 4, self._api.get_tcp_table),
                ("tcp_ipv6", "TCP", 6, self._api.get_tcp_table),
                ("udp_ipv4", "UDP", 4, self._api.get_udp_table),
                ("udp_ipv6", "UDP", 6, self._api.get_udp_table),
            )

            for source, protocol, family, get_table in table_requests:
                try:
                    table = get_table(family)
                except OSError as exc:
                    errors[source] = self._error_code(exc)
                    table_snapshots[source] = EndpointTableSnapshot("unavailable")
                    cycle_complete = False
                    continue
                if not isinstance(table, EndpointTableData):
                    errors[source] = "invalid_api_response"
                    table_snapshots[source] = EndpointTableSnapshot("unavailable")
                    cycle_complete = False
                    continue

                success_count += 1
                try:
                    (
                        source_changes,
                        source_complete,
                        invalid,
                        duplicates,
                        dropped,
                        observed_records,
                    ) = self._apply_table(source, protocol, family, table)
                except EndpointDataError:
                    errors[source] = "invalid_api_response"
                    table_snapshots[source] = EndpointTableSnapshot("unavailable")
                    cycle_complete = False
                    continue
                changes.extend(source_changes)
                self._invalid_record_count += invalid
                self._duplicate_record_count += duplicates
                self._dropped_record_count += dropped
                table_snapshots[source] = EndpointTableSnapshot(
                    "complete" if source_complete else "partial",
                    observed_records,
                )
                if not source_complete:
                    errors[source] = "incomplete_snapshot"
                    cycle_complete = False

            self._source_errors = errors
            self._snapshot_complete = cycle_complete
            if cycle_complete:
                self._last_successful_poll_at = poll_time
                self._state = "ready"
                self._reason = None
            elif success_count:
                self._state = "degraded"
                self._reason = "One or more endpoint tables were unavailable or incomplete."
            else:
                self._state = "unavailable"
                self._reason = "No endpoint table could be read."
            if not cycle_complete:
                self._poll_error_count += 1

            return EndpointPollResult(
                changes=tuple(changes),
                complete=cycle_complete,
                status=self._status_locked(),
                table_snapshots=table_snapshots,
            )

    def _apply_table(
        self,
        source: str,
        protocol: str,
        address_family: int,
        table: EndpointTableData,
    ) -> tuple[list[EndpointChange], bool, int, int, int, tuple[EndpointRecord, ...]]:
        previous = self._previous.get(source, {})
        current: dict[tuple[object, ...], EndpointRecord] = {}
        if (
            not isinstance(table.records, (tuple, list))
            or type(table.complete) is not bool
            or type(table.dropped_count) is not int
            or table.dropped_count < 0
        ):
            raise EndpointDataError("Endpoint table response is malformed.")
        invalid_count = 0
        duplicate_count = 0
        dropped_count = max(0, table.dropped_count)
        complete = table.complete and table.dropped_count == 0
        records = table.records
        if len(records) > self.max_entries_per_table:
            dropped_count += len(records) - self.max_entries_per_table
            records = records[: self.max_entries_per_table]
            complete = False

        for record in records:
            try:
                self._validate_record(record, protocol, address_family)
            except EndpointDataError:
                invalid_count += 1
                complete = False
                continue
            key = self._endpoint_key(record)
            existing = current.get(key)
            if existing is not None:
                duplicate_count += 1
                if existing != record:
                    invalid_count += 1
                    complete = False
                continue
            current[key] = record

        changes: list[EndpointChange] = []
        for key, record in current.items():
            old_record = previous.get(key)
            if old_record is None:
                changes.append(
                    EndpointChange(EndpointChangeType.NEW, protocol, None, record)
                )
            elif old_record != record:
                changes.append(
                    EndpointChange(
                        EndpointChangeType.CHANGED, protocol, old_record, record
                    )
                )

        if complete:
            for key, old_record in previous.items():
                if key not in current:
                    changes.append(
                        EndpointChange(
                            EndpointChangeType.DISAPPEARED,
                            protocol,
                            old_record,
                            None,
                        )
                    )
            self._previous[source] = current
        else:
            merged = previous.copy()
            for key, record in current.items():
                if key in merged or len(merged) < self.max_entries_per_table:
                    merged[key] = record
                else:
                    dropped_count += 1
            self._previous[source] = merged
        return (
            changes,
            complete,
            invalid_count,
            duplicate_count,
            dropped_count,
            tuple(current.values()),
        )

    @staticmethod
    def _validate_record(
        record: EndpointRecord, protocol: str, address_family: int
    ) -> None:
        if not isinstance(record, EndpointRecord):
            raise EndpointDataError("Endpoint row has an unexpected type.")
        if (
            record.source_type != ENDPOINT_SNAPSHOT_SOURCE
            or record.protocol != protocol
            or record.address_family != address_family
        ):
            raise EndpointDataError("Endpoint row identity does not match its table.")
        if (
            type(record.address_family) is not int
            or type(record.local_port) is not int
            or type(record.process_id) not in (int, type(None))
            or type(record.local_address) is not str
            or type(record.protocol) is not str
            or type(record.source_type) is not str
            or type(record.local_scope_id) not in (int, type(None))
            or type(record.remote_scope_id) not in (int, type(None))
            or type(record.remote_port) not in (int, type(None))
            or type(record.tcp_state) not in (int, type(None))
        ):
            raise EndpointDataError("Endpoint row contains fields of invalid types.")
        if record.remote_address is not None and type(record.remote_address) is not str:
            raise EndpointDataError("Remote address has an invalid type.")
        try:
            parsed_local = ipaddress.ip_address(record.local_address)
            if parsed_local.version != address_family:
                raise EndpointDataError("Local address family mismatch.")
            if record.remote_address is not None:
                parsed_remote = ipaddress.ip_address(record.remote_address)
                if parsed_remote.version != address_family:
                    raise EndpointDataError("Remote address family mismatch.")
        except ValueError as exc:
            raise EndpointDataError("Endpoint address is malformed.") from exc

        if not 0 <= record.local_port <= 65535:
            raise EndpointDataError("Local port is outside its valid range.")
        if record.remote_port is not None and not 0 <= record.remote_port <= 65535:
            raise EndpointDataError("Remote port is outside its valid range.")
        if record.process_id is not None and record.process_id < 0:
            raise EndpointDataError("Process ID is outside its valid range.")
        if record.protocol == "TCP" and (
            record.tcp_state is None or not 0 <= record.tcp_state <= 0xFFFFFFFF
        ):
            raise EndpointDataError("TCP state is outside its valid range.")
        for scope_id in (record.local_scope_id, record.remote_scope_id):
            if scope_id is not None and not 0 <= scope_id <= 0xFFFFFFFF:
                raise EndpointDataError("IPv6 scope ID is outside its valid range.")
        if address_family == 4 and (
            record.local_scope_id is not None or record.remote_scope_id is not None
        ):
            raise EndpointDataError("IPv4 rows cannot contain IPv6 scope IDs.")
        if record.remote_address is None and (
            record.remote_scope_id is not None
            or (record.protocol == "TCP" and record.remote_port is not None)
        ):
            raise EndpointDataError("Remote-only fields require a remote address.")
        if record.protocol == "UDP":
            if (
                record.remote_address is not None
                or record.remote_port is not None
                or record.tcp_state is not None
            ):
                raise EndpointDataError("UDP rows cannot contain a remote peer or TCP state.")
        elif record.tcp_state is None:
            raise EndpointDataError("TCP row is missing its state.")
        elif record.tcp_state == TCP_STATE_LISTEN:
            if record.remote_address is not None or record.remote_port is not None:
                raise EndpointDataError("TCP listener cannot claim a remote peer.")
        elif record.remote_address is None or record.remote_port is None:
            raise EndpointDataError("TCP connection is missing a remote endpoint.")

    @staticmethod
    def _endpoint_key(record: EndpointRecord) -> tuple[object, ...]:
        return (
            record.protocol,
            record.address_family,
            record.process_id,
            record.local_address,
            record.local_port,
            record.local_scope_id,
            record.remote_address,
            record.remote_port,
            record.remote_scope_id,
        )

    @staticmethod
    def _error_code(error: OSError) -> str:
        code = getattr(error, "code", None)
        if isinstance(error, PermissionError) or code == ERROR_ACCESS_DENIED:
            return "access_denied"
        if code == ERROR_NOT_SUPPORTED:
            return "not_supported"
        if isinstance(code, str):
            return code
        if isinstance(code, int):
            return f"windows_error_{code}"
        return "os_error"

    def stop(self) -> EndpointCollectorStatus:
        with self._lock:
            self._state = "stopped"
            self._reason = "Endpoint snapshot collector was stopped."
            return self._status_locked()

    def get_status(self) -> EndpointCollectorStatus:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> EndpointCollectorStatus:
        tcp_count = sum(
            len(records)
            for source, records in self._previous.items()
            if source.startswith("tcp_")
        )
        udp_count = sum(
            len(records)
            for source, records in self._previous.items()
            if source.startswith("udp_")
        )
        return EndpointCollectorStatus(
            source_type=ENDPOINT_SNAPSHOT_SOURCE,
            collector_state=self._state,
            platform_supported=self._platform_supported,
            last_poll_at=self._last_poll_at,
            last_successful_poll_at=self._last_successful_poll_at,
            poll_count=self._poll_count,
            poll_error_count=self._poll_error_count,
            invalid_record_count=self._invalid_record_count,
            duplicate_record_count=self._duplicate_record_count,
            dropped_record_count=self._dropped_record_count,
            tcp_endpoint_count=tcp_count,
            udp_endpoint_count=udp_count,
            snapshot_complete=self._snapshot_complete,
            source_errors=dict(self._source_errors),
            reason=self._reason,
        )
