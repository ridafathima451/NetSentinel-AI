from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import re
import secrets
import sys
import threading
import time
from typing import Callable

from app.services.windows_interface_telemetry import (
    IF_OPER_STATUS_NAMES,
    MAX_WINDOWS_INTERFACES,
    InterfaceCounterApi,
    InterfaceCounterDataError,
    InterfaceCounterRecord,
    InterfaceCounterTable,
    InterfaceTrafficSample,
    InterfaceTelemetryPollResult,
    TelemetryCollectorStoppedError,
    TelemetryPollIntervalError,
    WindowsInterfaceCounterApi,
    WindowsInterfaceTelemetryCollector,
)


SOURCE_TYPE = "windows_interface_counters"
DEFAULT_SESSION_POLL_INTERVAL_SECONDS = 2.0
MAX_SESSION_JOIN_SECONDS = 3.0
_INVALID_LABEL_CHARS = re.compile(r"[^A-Za-z0-9 _().-]+")
_MAC_ADDRESS = re.compile(r"(?i)(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}")
_COMPACT_MAC_ADDRESS = re.compile(r"(?i)\b[0-9a-f]{12}\b")
_DOTTED_MAC_ADDRESS = re.compile(r"(?i)\b(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}\b")
_IPV4_ADDRESS = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
logger = logging.getLogger("netsentinel.service.interface_telemetry")


class TelemetrySessionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        status_code: int,
        error_code: str,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(message)


class WindowsInterfaceTelemetrySession:
    """Owns one explicit, bounded polling session for one interface."""

    def __init__(
        self,
        *,
        api_factory: Callable[[], InterfaceCounterApi] = WindowsInterfaceCounterApi,
        platform_name: str | None = None,
        poll_interval_seconds: float = DEFAULT_SESSION_POLL_INTERVAL_SECONDS,
        monotonic_clock: Callable[[], float] = time.monotonic,
        utc_clock: Callable[[], datetime] | None = None,
        thread_factory: Callable[..., threading.Thread] = threading.Thread,
    ) -> None:
        if (
            not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or poll_interval_seconds < 1.0
        ):
            raise ValueError("The session poll interval must be at least one second.")
        self.poll_interval_seconds = float(poll_interval_seconds)
        self._api_factory = api_factory
        self._platform_supported = (platform_name or sys.platform) == "win32"
        self._monotonic_clock = monotonic_clock
        self._utc_clock = utc_clock or (lambda: datetime.now(timezone.utc))
        self._thread_factory = thread_factory
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._collector: WindowsInterfaceTelemetryCollector | None = None
        self._id_by_guid: dict[str, str] = {}
        self._guid_by_id: dict[str, str] = {}
        self._selected_guid: str | None = None
        self._selected_interface_id: str | None = None
        self._selected_label: str | None = None
        self._selected_interface_status: str | None = None
        self._selected_interface_available: bool | None = None
        self._session_state = "not_started" if self._platform_supported else "unsupported"
        self._session_active = False
        self._started_at: datetime | None = None
        self._last_poll_at: datetime | None = None
        self._last_successful_measurement_at: datetime | None = None
        self._poll_count = 0
        self._poll_error_count = 0
        self._latest_measurement: dict[str, object] | None = None
        self._error_code: str | None = None
        self._message = (
            "Select an interface and start telemetry to begin polling."
            if self._platform_supported
            else "Windows interface telemetry is unavailable on this operating system."
        )

    def list_interfaces(self) -> dict[str, object]:
        if not self._platform_supported:
            return {
                "source_type": SOURCE_TYPE,
                "supported": False,
                "complete": False,
                "status": "unsupported",
                "interfaces": [],
                "error_code": "unsupported_platform",
                "message": "Windows interface telemetry is only available on Windows.",
            }

        try:
            api = self._api_factory()
            table = api.get_interface_counters()
        except OSError as exc:
            return self._unavailable_interface_list(self._safe_error_code(exc))
        if not self._is_valid_table(table):
            return self._unavailable_interface_list("invalid_response")

        records, invalid_count, duplicate_count, dropped_count = self._validated_records(table)
        complete = (
            table.complete
            and invalid_count == 0
            and duplicate_count == 0
            and dropped_count == 0
        )
        options: list[dict[str, object]] = []
        present_guids = set()
        for record in records:
            guid = record.interface_guid.lower()
            present_guids.add(guid)
            interface_id = self._get_or_create_interface_id(guid)
            options.append(
                {
                    "interface_id": interface_id,
                    "label": self._safe_label(record.alias, len(options) + 1),
                    "operational_status": IF_OPER_STATUS_NAMES[record.oper_status],
                    "selectable": complete and record.oper_status == 1,
                }
            )
        self._prune_interface_ids(present_guids)
        return {
            "source_type": SOURCE_TYPE,
            "supported": True,
            "complete": complete,
            "status": "available" if complete else "partial",
            "interfaces": options,
            "error_code": None if complete else "incomplete_inventory",
            "message": (
                None
                if complete
                else "Some Windows interface rows were invalid, duplicated, or omitted."
            ),
        }

    def start(self, interface_id: str) -> dict[str, object]:
        if not self._platform_supported:
            with self._lock:
                self._session_state = "unsupported"
                self._message = (
                    "Windows interface telemetry is only available on Windows."
                )
                return self._status_locked()

        with self._lock:
            self._finalize_finished_thread_locked()
            if self._session_active or (
                self._thread is not None and self._thread.is_alive()
            ):
                raise TelemetrySessionError(
                    "A Windows interface telemetry session is already active.",
                    status_code=409,
                    error_code="session_already_active",
                )
            interface_guid = self._guid_by_id.get(interface_id)
            if interface_guid is None:
                raise TelemetrySessionError(
                    "Refresh the interface list and select an available interface.",
                    status_code=404,
                    error_code="interface_not_found",
                )

            try:
                api = self._api_factory()
                table = api.get_interface_counters()
            except OSError as exc:
                self._session_state = "unavailable"
                self._error_code = self._safe_error_code(exc)
                self._message = "Windows interface counters could not be read."
                raise TelemetrySessionError(
                    self._message,
                    status_code=503,
                    error_code=self._error_code,
                ) from exc
            if not self._is_valid_table(table):
                raise TelemetrySessionError(
                    "Windows interface counters returned an invalid response.",
                    status_code=503,
                    error_code="invalid_response",
                )

            records, invalid_count, duplicate_count, dropped_count = self._validated_records(table)
            if (
                not table.complete
                or invalid_count
                or duplicate_count
                or dropped_count
            ):
                raise TelemetrySessionError(
                    "The current interface inventory is incomplete; refresh and retry.",
                    status_code=409,
                    error_code="incomplete_inventory",
                )

            selected = next(
                (
                    record
                    for record in records
                    if record.interface_guid.lower() == interface_guid
                ),
                None,
            )
            if selected is None:
                self._id_by_guid.pop(interface_guid, None)
                self._guid_by_id.pop(interface_id, None)
                raise TelemetrySessionError(
                    "The selected interface is no longer available; refresh the list.",
                    status_code=409,
                    error_code="interface_missing",
                )
            if selected.oper_status != 1:
                raise TelemetrySessionError(
                    "The selected interface is not operationally up.",
                    status_code=409,
                    error_code="interface_not_up",
                )

            self._collector = WindowsInterfaceTelemetryCollector(
                api,
                platform_name="win32",
                max_interfaces=MAX_WINDOWS_INTERFACES,
                min_poll_interval_seconds=1.0,
                monotonic_clock=self._monotonic_clock,
                utc_clock=self._utc_clock,
            )
            self._selected_guid = interface_guid
            self._selected_interface_id = interface_id
            self._selected_label = self._safe_label(selected.alias, 1)
            self._selected_interface_status = "up"
            self._selected_interface_available = True
            self._session_state = "starting"
            self._session_active = True
            self._started_at = self._utc_clock().astimezone(timezone.utc)
            self._last_poll_at = None
            self._last_successful_measurement_at = None
            self._poll_count = 0
            self._poll_error_count = 0
            self._latest_measurement = None
            self._error_code = None
            self._message = "The selected interface telemetry session is starting."
            self._stop_event = threading.Event()
            thread = self._thread_factory(
                target=self._poll_loop,
                name="netsentinel-interface-telemetry",
                daemon=True,
            )
            self._thread = thread
            try:
                thread.start()
            except Exception as exc:
                self._collector.stop()
                self._collector = None
                self._thread = None
                self._session_active = False
                self._session_state = "unavailable"
                self._selected_interface_available = False
                self._error_code = "worker_start_failed"
                self._message = "The interface telemetry worker could not be started."
                raise TelemetrySessionError(
                    self._message,
                    status_code=503,
                    error_code="worker_start_failed",
                ) from exc
            return self._status_locked()

    def latest(self) -> dict[str, object]:
        with self._lock:
            self._finalize_finished_thread_locked()
            return self._status_locked()

    def stop(self) -> dict[str, object]:
        with self._lock:
            self._finalize_finished_thread_locked()
            thread = self._thread
            if not self._session_active and thread is None:
                return self._status_locked()
            self._session_state = "stopping"
            self._message = "Stopping the Windows interface telemetry session."
            self._stop_event.set()

        if thread is not None:
            thread.join(timeout=MAX_SESSION_JOIN_SECONDS)

        with self._lock:
            if thread is not None and thread.is_alive():
                self._error_code = "stop_timeout"
                self._message = "The telemetry worker has not stopped yet."
                return self._status_locked()
            self._finalize_stopped_locked()
            return self._status_locked()

    def shutdown(self) -> None:
        self.stop()

    def _poll_loop(self) -> None:
        collector = self._collector
        if collector is None:
            return
        try:
            while not self._stop_event.is_set():
                try:
                    result = collector.poll_once()
                    self._record_poll_result(result)
                except TelemetryPollIntervalError:
                    self._record_poll_error("poll_rate_limited")
                except TelemetryCollectorStoppedError:
                    break
                except Exception as exc:
                    logger.error(
                        "Windows interface telemetry poll failed (%s)",
                        type(exc).__name__,
                    )
                    self._record_poll_error("collector_error")
                if self._stop_event.wait(self.poll_interval_seconds):
                    break
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    collector.stop()
                    self._thread = None
                    self._session_active = False
                    if self._session_state == "stopping":
                        self._finalize_stopped_locked()
                    else:
                        self._collector = None
                        self._session_state = "unavailable"
                        self._latest_measurement = None
                        self._selected_interface_available = False
                        self._error_code = self._error_code or "worker_stopped"
                        self._message = "The interface telemetry worker stopped unexpectedly."

    def _record_poll_result(self, result: InterfaceTelemetryPollResult) -> None:
        with self._lock:
            if (
                not self._session_active
                or self._collector is None
                or self._session_state == "stopping"
                or self._stop_event.is_set()
            ):
                return
            status = result.status
            self._poll_count = status.poll_count
            self._poll_error_count = status.poll_error_count
            self._last_poll_at = status.last_poll_at
            if not result.complete:
                self._session_state = "degraded"
                self._latest_measurement = None
                self._selected_interface_available = None
                self._error_code = status.error_code or "incomplete_snapshot"
                self._message = "The latest interface counter snapshot is incomplete."
                return

            sample = next(
                (
                    item
                    for item in result.samples
                    if item.interface_guid == self._selected_guid
                ),
                None,
            )
            if sample is None:
                self._session_state = "degraded"
                self._latest_measurement = None
                self._selected_interface_available = False
                self._selected_interface_status = None
                self._error_code = "interface_missing"
                self._message = (
                    "The selected interface was absent from the complete snapshot."
                )
                return

            self._selected_interface_available = True
            self._selected_interface_status = sample.interface_oper_status
            if sample.interface_oper_status != "up":
                self._session_state = "degraded"
                self._latest_measurement = None
                self._error_code = "interface_not_up"
                self._message = (
                    "The selected interface is not operationally up; rates are unavailable."
                )
                return
            self._selected_label = self._safe_label(
                sample.interface_alias, 1, fallback=self._selected_label
            )
            self._latest_measurement = self._measurement_response(sample)
            self._session_state = "running"
            self._error_code = None
            self._message = None
            if sample.measurement_status == "measured":
                self._last_successful_measurement_at = sample.observed_at

    def _record_poll_error(self, error_code: str) -> None:
        with self._lock:
            if (
                not self._session_active
                or self._session_state == "stopping"
                or self._stop_event.is_set()
            ):
                return
            self._poll_error_count += 1
            self._session_state = "degraded"
            self._latest_measurement = None
            self._selected_interface_available = None
            self._error_code = error_code
            self._message = "The latest interface counter poll failed."

    def _measurement_response(
        self,
        sample: InterfaceTrafficSample,
    ) -> dict[str, object]:
        measured = (
            sample.measurement_status == "measured"
            and sample.interval_delta is not None
            and sample.interval_seconds is not None
            and sample.interval_seconds > 0
            and math.isfinite(sample.interval_seconds)
        )
        incoming_packets_per_second = None
        outgoing_packets_per_second = None
        if measured:
            incoming_packets_per_second = (
                sample.interval_delta.in_unicast_packets
                + sample.interval_delta.in_non_unicast_packets
            ) / sample.interval_seconds
            outgoing_packets_per_second = (
                sample.interval_delta.out_unicast_packets
                + sample.interval_delta.out_non_unicast_packets
            ) / sample.interval_seconds
            if not all(
                isinstance(value, (int, float)) and math.isfinite(value)
                for value in (
                    sample.in_octets_per_second,
                    sample.out_octets_per_second,
                    incoming_packets_per_second,
                    outgoing_packets_per_second,
                )
            ):
                measured = False
                incoming_packets_per_second = None
                outgoing_packets_per_second = None

        return {
            "source_type": SOURCE_TYPE,
            "measurement_type": "per_interface_counter_delta",
            "interface_id": self._selected_interface_id,
            "interface_label": self._selected_label or "Windows network interface",
            "operational_status": sample.interface_oper_status,
            "observed_at": sample.observed_at,
            "interval_seconds": sample.interval_seconds,
            "measurement_status": (
                sample.measurement_status if measured else (
                    "interval_unavailable"
                    if sample.measurement_status == "measured"
                    else sample.measurement_status
                )
            ),
            "incoming_bytes_per_second": (
                sample.in_octets_per_second if measured else None
            ),
            "outgoing_bytes_per_second": (
                sample.out_octets_per_second if measured else None
            ),
            "incoming_packets_per_second": (
                incoming_packets_per_second if measured else None
            ),
            "outgoing_packets_per_second": (
                outgoing_packets_per_second if measured else None
            ),
        }

    def _status_locked(self) -> dict[str, object]:
        return {
            "source_type": SOURCE_TYPE,
            "supported": self._platform_supported,
            "session_state": self._session_state,
            "session_active": self._session_active,
            "selected_interface_id": self._selected_interface_id,
            "selected_interface_label": self._selected_label,
            "selected_interface_status": self._selected_interface_status,
            "selected_interface_available": (
                bool(self._selected_interface_available)
                if self._selected_interface_available is not None
                else None
            ),
            "poll_interval_seconds": self.poll_interval_seconds,
            "started_at": self._started_at,
            "last_poll_at": self._last_poll_at,
            "last_successful_measurement_at": (
                self._last_successful_measurement_at
            ),
            "poll_count": self._poll_count,
            "poll_error_count": self._poll_error_count,
            "latest_measurement": self._latest_measurement,
            "error_code": self._error_code,
            "message": self._message,
        }

    def _finalize_finished_thread_locked(self) -> None:
        if self._thread is not None and not self._thread.is_alive():
            if self._collector is not None:
                self._collector.stop()
            self._thread = None
            self._session_active = False
            if self._session_state == "stopping":
                self._finalize_stopped_locked()

    def _finalize_stopped_locked(self) -> None:
        if self._collector is not None:
            self._collector.stop()
        self._collector = None
        self._thread = None
        self._session_active = False
        self._session_state = "stopped"
        self._selected_guid = None
        self._latest_measurement = None
        self._selected_interface_available = False
        self._error_code = None
        self._message = "The Windows interface telemetry session is stopped."

    def _validated_records(
        self,
        table: InterfaceCounterTable,
    ) -> tuple[list[InterfaceCounterRecord], int, int, int]:
        records: list[InterfaceCounterRecord] = []
        seen: set[str] = set()
        invalid_count = 0
        duplicate_count = 0
        dropped_count = table.dropped_count
        for record in table.records[:MAX_WINDOWS_INTERFACES]:
            try:
                WindowsInterfaceTelemetryCollector._validate_record(record)
            except InterfaceCounterDataError:
                invalid_count += 1
                continue
            guid = record.interface_guid.lower()
            if guid in seen:
                duplicate_count += 1
                continue
            seen.add(guid)
            records.append(record)
        dropped_count += max(0, len(table.records) - MAX_WINDOWS_INTERFACES)
        return records, invalid_count, duplicate_count, dropped_count

    @staticmethod
    def _is_valid_table(table: object) -> bool:
        return (
            isinstance(table, InterfaceCounterTable)
            and type(table.complete) is bool
            and type(table.dropped_count) is int
            and table.dropped_count >= 0
            and isinstance(table.records, (tuple, list))
        )

    def _get_or_create_interface_id(self, guid: str) -> str:
        with self._lock:
            interface_id = self._id_by_guid.get(guid)
            if interface_id is None:
                interface_id = secrets.token_urlsafe(18)
                self._id_by_guid[guid] = interface_id
                self._guid_by_id[interface_id] = guid
            return interface_id

    def _prune_interface_ids(self, present_guids: set[str]) -> None:
        with self._lock:
            keep = set(present_guids)
            if self._selected_guid is not None:
                keep.add(self._selected_guid)
            for guid in tuple(self._id_by_guid):
                if guid not in keep:
                    interface_id = self._id_by_guid.pop(guid)
                    self._guid_by_id.pop(interface_id, None)

    @staticmethod
    def _safe_label(
        alias: str | None,
        ordinal: int,
        *,
        fallback: str | None = None,
    ) -> str:
        candidate = " ".join((alias or "").split()).strip()
        if (
            not candidate
            or ":" in candidate
            or _MAC_ADDRESS.search(candidate)
            or _COMPACT_MAC_ADDRESS.search(candidate)
            or _DOTTED_MAC_ADDRESS.search(candidate)
            or _IPV4_ADDRESS.search(candidate)
        ):
            candidate = fallback or f"Windows network interface {ordinal}"
        candidate = _INVALID_LABEL_CHARS.sub("", candidate).strip()
        return candidate[:80] or f"Windows network interface {ordinal}"

    @staticmethod
    def _safe_error_code(error: OSError) -> str:
        code = getattr(error, "code", None)
        if isinstance(error, PermissionError) or code == 5:
            return "access_denied"
        if isinstance(code, int) and 0 <= code <= 65535:
            return f"windows_error_{code}"
        if isinstance(code, str) and re.fullmatch(r"[a-z0-9_]{1,48}", code):
            return code
        return "os_error"

    def _unavailable_interface_list(self, error_code: str) -> dict[str, object]:
        with self._lock:
            if not self._session_active:
                self._session_state = "unavailable"
                self._error_code = error_code
                self._message = "Windows interface counters could not be read."
        return {
            "source_type": SOURCE_TYPE,
            "supported": True,
            "complete": False,
            "status": "unavailable",
            "interfaces": [],
            "error_code": error_code,
            "message": "Windows interface counters could not be read.",
        }


_session: WindowsInterfaceTelemetrySession | None = None
_session_lock = threading.Lock()


def get_windows_interface_telemetry_session() -> WindowsInterfaceTelemetrySession:
    global _session
    with _session_lock:
        if _session is None:
            _session = WindowsInterfaceTelemetrySession()
        return _session


def shutdown_windows_interface_telemetry_session() -> None:
    with _session_lock:
        session = _session
    if session is not None:
        session.shutdown()
