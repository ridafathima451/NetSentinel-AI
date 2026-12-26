"""Metadata-only decoder and flow aggregator for Kernel-Network ETW records.

This module deliberately does not create or control ETW trace sessions.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
import ctypes
import ipaddress
import os
import threading
from typing import Any, Mapping, Protocol
import uuid


KERNEL_NETWORK_PROVIDER_GUID = "7dd42a49-5329-4832-8dfd-43d979153a88"
ETW_SOURCE_TYPE = "windows_etw_metadata"
UDP_IDLE_TIMEOUT_SECONDS = 120.0
TCP_IDLE_TIMEOUT_SECONDS = 900.0

ERROR_SUCCESS = 0
ERROR_INSUFFICIENT_BUFFER = 122
MAX_TDH_SCHEMA_BYTES = 1024 * 1024
MAX_TDH_PROPERTIES = 256

TDH_INTYPE_UINT16 = 2
TDH_INTYPE_UINT32 = 3
TDH_INTYPE_BINARY = 14
TDH_OUTTYPE_UNSIGNED_INT = 8
TDH_OUTTYPE_PORT = 15
TDH_OUTTYPE_IPV4 = 16
TDH_OUTTYPE_IPV6 = 17

PROPERTY_STRUCT = 0x0001
PROPERTY_PARAM_LENGTH = 0x0002
PROPERTY_PARAM_COUNT = 0x0004
PROPERTY_WBEM_XML_FRAGMENT = 0x0008
PROPERTY_PARAM_FIXED_LENGTH = 0x0010
PROPERTY_PARAM_FIXED_COUNT = 0x0020
PROPERTY_HAS_CUSTOM_SCHEMA = 0x0080
UNSUPPORTED_PROPERTY_FLAGS = (
    PROPERTY_STRUCT
    | PROPERTY_PARAM_LENGTH
    | PROPERTY_PARAM_COUNT
    | PROPERTY_WBEM_XML_FRAGMENT
    | PROPERTY_PARAM_FIXED_LENGTH
    | PROPERTY_PARAM_FIXED_COUNT
    | PROPERTY_HAS_CUSTOM_SCHEMA
)


class EtwDecodeError(ValueError):
    """A supported ETW event could not be decoded safely."""

    def __init__(self, message: str, *, schema_compatible: bool | None = None):
        super().__init__(message)
        self.schema_compatible = schema_compatible


class UnsupportedEtwEventError(EtwDecodeError):
    """The provider, event ID, or version is outside the allowlist."""


@dataclass(frozen=True)
class TdhPropertySchema:
    in_type: int
    out_type: int
    is_array: bool = False
    is_struct: bool = False
    is_dynamic: bool = False


@dataclass(frozen=True)
class TdhDecodedRecord:
    provider_guid: str
    event_id: int
    version: int
    timestamp: datetime
    properties: Mapping[str, Any]
    property_schema: Mapping[str, TdhPropertySchema]


class ByteDirection(str, Enum):
    SENT = "sent"
    RECEIVED = "received"


class LifecycleEvent(str, Enum):
    ESTABLISHED = "established"
    CLOSED = "closed"


@dataclass(frozen=True)
class _PropertySpec:
    in_type: int
    out_type: int
    byte_length: int
    kind: str


@dataclass(frozen=True)
class _EventContract:
    event_id: int
    version: int
    protocol: str
    address_family: int
    direction: ByteDirection | None
    lifecycle: LifecycleEvent | None
    properties: Mapping[str, _PropertySpec]


def _property_specs(address_family: int, *, has_size: bool) -> dict[str, _PropertySpec]:
    address_spec = (
        _PropertySpec(TDH_INTYPE_UINT32, TDH_OUTTYPE_IPV4, 4, "ipv4")
        if address_family == 4
        else _PropertySpec(TDH_INTYPE_BINARY, TDH_OUTTYPE_IPV6, 16, "ipv6")
    )
    specs = {
        "PID": _PropertySpec(
            TDH_INTYPE_UINT32, TDH_OUTTYPE_UNSIGNED_INT, 4, "uint"
        ),
        "saddr": address_spec,
        "daddr": address_spec,
        "sport": _PropertySpec(TDH_INTYPE_UINT16, TDH_OUTTYPE_PORT, 2, "uint"),
        "dport": _PropertySpec(TDH_INTYPE_UINT16, TDH_OUTTYPE_PORT, 2, "uint"),
        "connid": _PropertySpec(
            TDH_INTYPE_UINT32, TDH_OUTTYPE_UNSIGNED_INT, 4, "uint"
        ),
    }
    if has_size:
        specs["size"] = _PropertySpec(
            TDH_INTYPE_UINT32, TDH_OUTTYPE_UNSIGNED_INT, 4, "uint"
        )
    return specs


def _contract(
    event_id: int,
    protocol: str,
    address_family: int,
    *,
    direction: ByteDirection | None = None,
    lifecycle: LifecycleEvent | None = None,
) -> _EventContract:
    return _EventContract(
        event_id=event_id,
        version=0,
        protocol=protocol,
        address_family=address_family,
        direction=direction,
        lifecycle=lifecycle,
        properties=_property_specs(
            address_family, has_size=direction is not None
        ),
    )


_EVENT_CONTRACTS: dict[int, _EventContract] = {
    10: _contract(10, "TCP", 4, direction=ByteDirection.SENT),
    11: _contract(11, "TCP", 4, direction=ByteDirection.RECEIVED),
    13: _contract(13, "TCP", 4, lifecycle=LifecycleEvent.CLOSED),
    15: _contract(15, "TCP", 4, lifecycle=LifecycleEvent.ESTABLISHED),
    26: _contract(26, "TCP", 6, direction=ByteDirection.SENT),
    27: _contract(27, "TCP", 6, direction=ByteDirection.RECEIVED),
    29: _contract(29, "TCP", 6, lifecycle=LifecycleEvent.CLOSED),
    31: _contract(31, "TCP", 6, lifecycle=LifecycleEvent.ESTABLISHED),
    42: _contract(42, "UDP", 4, direction=ByteDirection.SENT),
    43: _contract(43, "UDP", 4, direction=ByteDirection.RECEIVED),
    58: _contract(58, "UDP", 6, direction=ByteDirection.SENT),
    59: _contract(59, "UDP", 6, direction=ByteDirection.RECEIVED),
}


@dataclass(frozen=True)
class KernelNetworkEvent:
    provider_guid: str
    event_id: int
    version: int
    timestamp: datetime
    protocol: str
    address_family: int
    source_ip: str
    destination_ip: str
    source_port: int
    destination_port: int
    process_id: int
    connection_id: int
    byte_count: int | None
    direction: ByteDirection | None
    lifecycle: LifecycleEvent | None


class KernelNetworkEventDecoder:
    """Validates the allowlisted event contract and returns typed metadata only."""

    def decode(self, record: TdhDecodedRecord) -> KernelNetworkEvent:
        if not isinstance(record.properties, Mapping) or not isinstance(
            record.property_schema, Mapping
        ):
            raise EtwDecodeError("ETW properties and schema must be mappings.")
        try:
            provider_guid = str(uuid.UUID(record.provider_guid))
        except (ValueError, AttributeError, TypeError) as exc:
            raise EtwDecodeError("Invalid ETW provider identity.") from exc

        if provider_guid != KERNEL_NETWORK_PROVIDER_GUID:
            raise UnsupportedEtwEventError(
                "ETW provider is not allowlisted."
            )

        contract = _EVENT_CONTRACTS.get(record.event_id)
        if contract is None or record.version != contract.version:
            raise UnsupportedEtwEventError(
                "ETW event ID or version is not allowlisted.",
                schema_compatible=False,
            )

        if not self._has_timezone(record.timestamp):
            raise EtwDecodeError(
                "ETW timestamp must be timezone-aware.",
                schema_compatible=True,
            )

        expected_names = set(contract.properties)
        if set(record.properties) != expected_names:
            raise EtwDecodeError(
                "ETW event has missing or unallowlisted property values.",
                schema_compatible=True,
            )
        if set(record.property_schema) != expected_names:
            raise EtwDecodeError(
                "ETW event schema is missing required properties.",
                schema_compatible=False,
            )

        for name, spec in contract.properties.items():
            observed = record.property_schema[name]
            if (
                not isinstance(observed, TdhPropertySchema)
                or observed.in_type != spec.in_type
                or observed.out_type != spec.out_type
                or observed.is_array
                or observed.is_struct
                or observed.is_dynamic
            ):
                raise EtwDecodeError(
                    "ETW property schema is incompatible.",
                    schema_compatible=False,
                )

        source_ip = self._decode_address(
            record.properties["saddr"], contract.address_family
        )
        destination_ip = self._decode_address(
            record.properties["daddr"], contract.address_family
        )
        source_port = self._unsigned_integer(record.properties["sport"], 16)
        destination_port = self._unsigned_integer(record.properties["dport"], 16)
        process_id = self._unsigned_integer(record.properties["PID"], 32)
        connection_id = self._unsigned_integer(record.properties["connid"], 32)

        byte_count = None
        if contract.direction is not None:
            byte_count = self._unsigned_integer(record.properties["size"], 32)

        return KernelNetworkEvent(
            provider_guid=provider_guid,
            event_id=record.event_id,
            version=record.version,
            timestamp=record.timestamp.astimezone(timezone.utc),
            protocol=contract.protocol,
            address_family=contract.address_family,
            source_ip=source_ip,
            destination_ip=destination_ip,
            source_port=source_port,
            destination_port=destination_port,
            process_id=process_id,
            connection_id=connection_id,
            byte_count=byte_count,
            direction=contract.direction,
            lifecycle=contract.lifecycle,
        )

    @staticmethod
    def _has_timezone(timestamp: Any) -> bool:
        return (
            isinstance(timestamp, datetime)
            and timestamp.tzinfo is not None
            and timestamp.utcoffset() is not None
        )

    @staticmethod
    def _unsigned_integer(value: Any, bits: int) -> int:
        if type(value) is not int or value < 0 or value >= 1 << bits:
            raise EtwDecodeError("ETW numeric property is outside its valid range.")
        return value

    @staticmethod
    def _decode_address(value: Any, address_family: int) -> str:
        if not isinstance(value, str):
            raise EtwDecodeError("ETW address property is malformed.")
        try:
            address = ipaddress.ip_address(value)
        except (ValueError, TypeError) as exc:
            raise EtwDecodeError("ETW address property is malformed.") from exc
        if address.version != address_family:
            raise EtwDecodeError("ETW address family does not match its event.")
        return str(address)


class TdhApi(Protocol):
    def get_event_identity(self, record: Any) -> tuple[str, int, int]: ...

    def get_event_schema(self, record: Any) -> Mapping[str, TdhPropertySchema]: ...

    def get_property(self, record: Any, name: str) -> bytes: ...


class TdhEventRecordReader:
    """Reads only contract-listed fields from a record through the TDH API."""

    def __init__(self, api: TdhApi):
        self._api = api

    def read(self, record: Any, timestamp: datetime) -> TdhDecodedRecord:
        if not KernelNetworkEventDecoder._has_timezone(timestamp):
            raise EtwDecodeError("ETW timestamp must be timezone-aware.")
        provider_guid, event_id, version = self._api.get_event_identity(record)
        try:
            provider_guid = str(uuid.UUID(provider_guid))
        except (ValueError, AttributeError, TypeError) as exc:
            raise EtwDecodeError("Invalid ETW provider identity.") from exc

        if provider_guid != KERNEL_NETWORK_PROVIDER_GUID:
            raise UnsupportedEtwEventError("ETW provider is not allowlisted.")

        contract = _EVENT_CONTRACTS.get(event_id)
        if contract is None or version != contract.version:
            raise UnsupportedEtwEventError(
                "ETW event ID or version is not allowlisted."
            )

        observed_schema = self._api.get_event_schema(record)
        if not isinstance(observed_schema, Mapping):
            raise EtwDecodeError(
                "TDH returned an invalid event schema.",
                schema_compatible=False,
            )
        selected_schema: dict[str, TdhPropertySchema] = {}
        for name, spec in contract.properties.items():
            property_schema = observed_schema.get(name)
            if not isinstance(property_schema, TdhPropertySchema):
                raise EtwDecodeError(
                    "ETW event schema is missing a required property.",
                    schema_compatible=False,
                )
            if (
                property_schema.in_type != spec.in_type
                or property_schema.out_type != spec.out_type
                or property_schema.is_array
                or property_schema.is_struct
                or property_schema.is_dynamic
            ):
                raise EtwDecodeError(
                    "ETW property schema is incompatible.",
                    schema_compatible=False,
                )
            selected_schema[name] = property_schema

        properties: dict[str, Any] = {}
        for name, spec in contract.properties.items():
            raw_value = self._api.get_property(record, name)
            if not isinstance(raw_value, bytes) or len(raw_value) != spec.byte_length:
                raise EtwDecodeError(
                    "ETW property has an unexpected binary length.",
                    schema_compatible=True,
                )
            properties[name] = self._decode_property(raw_value, spec)

        return TdhDecodedRecord(
            provider_guid=provider_guid,
            event_id=event_id,
            version=version,
            timestamp=timestamp,
            properties=properties,
            property_schema=selected_schema,
        )

    @staticmethod
    def _decode_property(raw_value: bytes, spec: _PropertySpec) -> Any:
        if spec.kind == "uint":
            return int.from_bytes(raw_value, byteorder="little", signed=False)
        if spec.kind in {"ipv4", "ipv6"}:
            address_type = (
                ipaddress.IPv4Address if spec.kind == "ipv4" else ipaddress.IPv6Address
            )
            try:
                return str(address_type(raw_value))
            except ipaddress.AddressValueError as exc:
                raise EtwDecodeError("ETW address bytes are malformed.") from exc
        raise EtwDecodeError("ETW property type is unsupported.")


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _EVENT_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("Id", ctypes.c_uint16),
        ("Version", ctypes.c_ubyte),
        ("Channel", ctypes.c_ubyte),
        ("Level", ctypes.c_ubyte),
        ("Opcode", ctypes.c_ubyte),
        ("Task", ctypes.c_uint16),
        ("Keyword", ctypes.c_uint64),
    ]


class _EVENT_HEADER(ctypes.Structure):
    _fields_ = [
        ("Size", ctypes.c_uint16),
        ("HeaderType", ctypes.c_uint16),
        ("Flags", ctypes.c_uint16),
        ("EventProperty", ctypes.c_uint16),
        ("ThreadId", ctypes.c_uint32),
        ("ProcessId", ctypes.c_uint32),
        ("TimeStamp", ctypes.c_int64),
        ("ProviderId", _GUID),
        ("EventDescriptor", _EVENT_DESCRIPTOR),
        ("KernelTime", ctypes.c_uint32),
        ("UserTime", ctypes.c_uint32),
        ("ActivityId", _GUID),
    ]


class _ETW_BUFFER_CONTEXT(ctypes.Structure):
    _fields_ = [
        ("ProcessorIndex", ctypes.c_uint16),
        ("LoggerId", ctypes.c_uint16),
    ]


class _EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("Header", _EVENT_HEADER),
        ("BufferContext", _ETW_BUFFER_CONTEXT),
        ("ExtendedDataCount", ctypes.c_uint16),
        ("UserDataLength", ctypes.c_uint16),
        ("ExtendedData", ctypes.c_void_p),
        # Required by the EVENT_RECORD ABI; never dereferenced or copied here.
        ("UserData", ctypes.c_void_p),
        ("UserContext", ctypes.c_void_p),
    ]


class _TRACE_EVENT_INFO_HEADER(ctypes.Structure):
    _fields_ = [
        ("ProviderGuid", _GUID),
        ("EventGuid", _GUID),
        ("EventDescriptor", _EVENT_DESCRIPTOR),
        ("DecodingSource", ctypes.c_uint32),
        ("ProviderNameOffset", ctypes.c_uint32),
        ("LevelNameOffset", ctypes.c_uint32),
        ("ChannelNameOffset", ctypes.c_uint32),
        ("KeywordsNameOffset", ctypes.c_uint32),
        ("TaskNameOffset", ctypes.c_uint32),
        ("OpcodeNameOffset", ctypes.c_uint32),
        ("EventMessageOffset", ctypes.c_uint32),
        ("ProviderMessageOffset", ctypes.c_uint32),
        ("BinaryXMLOffset", ctypes.c_uint32),
        ("BinaryXMLSize", ctypes.c_uint32),
        ("EventNameOffset", ctypes.c_uint32),
        ("EventAttributesOffset", ctypes.c_uint32),
        ("PropertyCount", ctypes.c_uint32),
        ("TopLevelPropertyCount", ctypes.c_uint32),
        ("Flags", ctypes.c_uint32),
    ]


class _EVENT_PROPERTY_NON_STRUCT(ctypes.Structure):
    _fields_ = [
        ("InType", ctypes.c_uint16),
        ("OutType", ctypes.c_uint16),
        ("MapNameOffset", ctypes.c_uint32),
    ]


class _EVENT_PROPERTY_STRUCT(ctypes.Structure):
    _fields_ = [
        ("StructStartIndex", ctypes.c_uint16),
        ("NumOfStructMembers", ctypes.c_uint16),
        ("Padding", ctypes.c_uint32),
    ]


class _EVENT_PROPERTY_TYPE(ctypes.Union):
    _fields_ = [
        ("NonStruct", _EVENT_PROPERTY_NON_STRUCT),
        ("Struct", _EVENT_PROPERTY_STRUCT),
    ]


class _EVENT_PROPERTY_INFO(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32),
        ("NameOffset", ctypes.c_uint32),
        ("Type", _EVENT_PROPERTY_TYPE),
        ("Count", ctypes.c_uint16),
        ("Length", ctypes.c_uint16),
        ("Reserved", ctypes.c_uint32),
    ]


class _PROPERTY_DATA_DESCRIPTOR(ctypes.Structure):
    _fields_ = [
        ("PropertyName", ctypes.c_size_t),
        ("ArrayIndex", ctypes.c_uint32),
        ("Reserved", ctypes.c_uint32),
    ]


class CtypesTdhApi:
    """Minimal TDH binding; it never creates, enables, or consumes a trace session."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise OSError("The TDH API is available only on Windows.")

        tdh = ctypes.WinDLL("tdh.dll", use_last_error=True)
        self._get_event_information = tdh.TdhGetEventInformation
        self._get_event_information.argtypes = [
            ctypes.POINTER(_EVENT_RECORD),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._get_event_information.restype = ctypes.c_uint32
        self._get_property_size = tdh.TdhGetPropertySize
        self._get_property_size.argtypes = [
            ctypes.POINTER(_EVENT_RECORD),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_PROPERTY_DATA_DESCRIPTOR),
            ctypes.POINTER(ctypes.c_uint32),
        ]
        self._get_property_size.restype = ctypes.c_uint32
        self._get_property = tdh.TdhGetProperty
        self._get_property.argtypes = [
            ctypes.POINTER(_EVENT_RECORD),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(_PROPERTY_DATA_DESCRIPTOR),
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_ubyte),
        ]
        self._get_property.restype = ctypes.c_uint32

    @staticmethod
    def _record_pointer(record: Any) -> ctypes.POINTER(_EVENT_RECORD):
        if record is None:
            raise EtwDecodeError("ETW event record is missing.")
        try:
            pointer = ctypes.cast(record, ctypes.POINTER(_EVENT_RECORD))
            if not pointer:
                raise EtwDecodeError("ETW event record is missing.")
            return pointer
        except (TypeError, ctypes.ArgumentError) as exc:
            raise EtwDecodeError("ETW event record has an invalid pointer.") from exc

    @staticmethod
    def _guid_string(value: _GUID) -> str:
        raw_guid = ctypes.string_at(ctypes.addressof(value), ctypes.sizeof(_GUID))
        return str(uuid.UUID(bytes_le=raw_guid))

    def get_event_identity(self, record: Any) -> tuple[str, int, int]:
        pointer = self._record_pointer(record)
        header = pointer.contents.Header
        descriptor = header.EventDescriptor
        return (
            self._guid_string(header.ProviderId),
            int(descriptor.Id),
            int(descriptor.Version),
        )

    def get_event_schema(self, record: Any) -> Mapping[str, TdhPropertySchema]:
        pointer = self._record_pointer(record)
        buffer_size = ctypes.c_uint32(0)
        status = self._get_event_information(
            pointer, 0, None, None, ctypes.byref(buffer_size)
        )
        if status not in (ERROR_SUCCESS, ERROR_INSUFFICIENT_BUFFER):
            raise EtwDecodeError(
                "TDH could not inspect the ETW event schema.",
                schema_compatible=False,
            )
        if buffer_size.value <= ctypes.sizeof(_TRACE_EVENT_INFO_HEADER):
            raise EtwDecodeError(
                "TDH returned an incomplete ETW event schema.",
                schema_compatible=False,
            )
        if buffer_size.value > MAX_TDH_SCHEMA_BYTES:
            raise EtwDecodeError(
                "TDH event schema exceeds the safe size limit.",
                schema_compatible=False,
            )

        buffer = ctypes.create_string_buffer(buffer_size.value)
        status = self._get_event_information(
            pointer,
            0,
            None,
            ctypes.cast(buffer, ctypes.c_void_p),
            ctypes.byref(buffer_size),
        )
        if status != ERROR_SUCCESS:
            raise EtwDecodeError(
                "TDH could not read the ETW event schema.",
                schema_compatible=False,
            )

        base_address = ctypes.addressof(buffer)
        header = ctypes.cast(
            base_address, ctypes.POINTER(_TRACE_EVENT_INFO_HEADER)
        ).contents
        identity = self.get_event_identity(record)
        if (
            self._guid_string(header.ProviderGuid) != identity[0]
            or int(header.EventDescriptor.Id) != identity[1]
            or int(header.EventDescriptor.Version) != identity[2]
        ):
            raise EtwDecodeError(
                "TDH schema identity does not match the ETW event.",
                schema_compatible=False,
            )
        if header.PropertyCount > MAX_TDH_PROPERTIES:
            raise EtwDecodeError(
                "TDH event schema has too many properties.",
                schema_compatible=False,
            )

        schema: dict[str, TdhPropertySchema] = {}
        properties_offset = ctypes.sizeof(_TRACE_EVENT_INFO_HEADER)
        properties_size = header.PropertyCount * ctypes.sizeof(_EVENT_PROPERTY_INFO)
        if properties_offset + properties_size > buffer_size.value:
            raise EtwDecodeError(
                "TDH event schema property table is truncated.",
                schema_compatible=False,
            )

        for index in range(header.PropertyCount):
            property_address = (
                base_address
                + properties_offset
                + index * ctypes.sizeof(_EVENT_PROPERTY_INFO)
            )
            info = ctypes.cast(
                property_address, ctypes.POINTER(_EVENT_PROPERTY_INFO)
            ).contents
            name = self._read_schema_string(
                base_address, buffer_size.value, int(info.NameOffset)
            )
            if name in schema:
                raise EtwDecodeError(
                    "TDH event schema contains duplicate property names.",
                    schema_compatible=False,
                )
            flags = int(info.Flags)
            schema[name] = TdhPropertySchema(
                in_type=int(info.Type.NonStruct.InType),
                out_type=int(info.Type.NonStruct.OutType),
                is_array=int(info.Count) != 1,
                is_struct=bool(flags & PROPERTY_STRUCT),
                is_dynamic=bool(flags & UNSUPPORTED_PROPERTY_FLAGS & ~PROPERTY_STRUCT),
            )
        return schema

    @staticmethod
    def _read_schema_string(base_address: int, buffer_size: int, offset: int) -> str:
        if offset <= 0 or offset >= buffer_size:
            raise EtwDecodeError(
                "TDH event schema contains an invalid property name.",
                schema_compatible=False,
            )
        raw = ctypes.string_at(base_address + offset, buffer_size - offset)
        terminator = None
        for index in range(0, len(raw) - 1, 2):
            if raw[index : index + 2] == b"\x00\x00":
                terminator = index
                break
        if terminator is None:
            raise EtwDecodeError(
                "TDH event schema property name is unterminated.",
                schema_compatible=False,
            )
        try:
            name = raw[:terminator].decode("utf-16-le")
        except UnicodeDecodeError as exc:
            raise EtwDecodeError(
                "TDH event schema property name is malformed.",
                schema_compatible=False,
            ) from exc
        if not name:
            raise EtwDecodeError(
                "TDH event schema property name is empty.",
                schema_compatible=False,
            )
        return name

    def get_property(self, record: Any, name: str) -> bytes:
        pointer = self._record_pointer(record)
        wide_name = ctypes.create_unicode_buffer(name)
        descriptor = _PROPERTY_DATA_DESCRIPTOR(
            ctypes.addressof(wide_name), 0xFFFFFFFF, 0
        )
        property_size = ctypes.c_uint32(0)
        status = self._get_property_size(
            pointer,
            0,
            None,
            1,
            ctypes.byref(descriptor),
            ctypes.byref(property_size),
        )
        if status != ERROR_SUCCESS or not 1 <= property_size.value <= 16:
            raise EtwDecodeError(
                "TDH could not read an allowlisted ETW property."
            )
        buffer = (ctypes.c_ubyte * property_size.value)()
        status = self._get_property(
            pointer,
            0,
            None,
            1,
            ctypes.byref(descriptor),
            property_size.value,
            buffer,
        )
        if status != ERROR_SUCCESS:
            raise EtwDecodeError(
                "TDH could not decode an allowlisted ETW property."
            )
        return bytes(buffer)


@dataclass(frozen=True)
class EtwFlowSnapshot:
    protocol: str
    address_family: int
    endpoint_a_ip: str
    endpoint_a_port: int
    endpoint_b_ip: str
    endpoint_b_port: int
    process_id: int
    connection_id: int
    first_seen: datetime
    last_seen: datetime
    bytes_sent: int | None
    bytes_received: int | None
    established_at: datetime | None
    closed_at: datetime | None
    observed_event_count: int
    out_of_order_event_count: int
    data_quality: tuple[str, ...]
    source_type: str = ETW_SOURCE_TYPE


@dataclass
class _EtwFlowState:
    protocol: str
    address_family: int
    endpoint_a: tuple[str, int]
    endpoint_b: tuple[str, int]
    process_id: int
    connection_id: int
    first_seen: datetime
    last_seen: datetime
    bytes_sent: int | None = None
    bytes_received: int | None = None
    established_at: datetime | None = None
    closed_at: datetime | None = None
    observed_event_count: int = 0
    out_of_order_event_count: int = 0


@dataclass(frozen=True)
class EtwAggregationResult:
    accepted: bool
    duplicate: bool = False
    dropped: bool = False
    completed_flow: EtwFlowSnapshot | None = None


class EtwMetadataFlowAggregator:
    """Thread-safe, bounded aggregation of decoded ETW metadata events."""

    def __init__(
        self,
        *,
        max_active_flows: int = 5000,
        max_deduplication_entries: int = 10000,
        udp_idle_timeout_sec: float = UDP_IDLE_TIMEOUT_SECONDS,
        tcp_idle_timeout_sec: float = TCP_IDLE_TIMEOUT_SECONDS,
    ) -> None:
        if max_active_flows < 1 or max_deduplication_entries < 1:
            raise ValueError("ETW flow and deduplication limits must be positive.")
        if udp_idle_timeout_sec <= 0 or tcp_idle_timeout_sec <= 0:
            raise ValueError("ETW flow idle timeouts must be positive.")
        self.max_active_flows = max_active_flows
        self.max_deduplication_entries = max_deduplication_entries
        self.udp_idle_timeout_sec = udp_idle_timeout_sec
        self.tcp_idle_timeout_sec = tcp_idle_timeout_sec
        self._flows: dict[tuple[Any, ...], _EtwFlowState] = {}
        self._recent_events: OrderedDict[tuple[Any, ...], None] = OrderedDict()
        self._lock = threading.RLock()
        self.accepted_event_count = 0
        self.duplicate_event_count = 0
        self.dropped_event_count = 0

    @staticmethod
    def _flow_key(event: KernelNetworkEvent) -> tuple[Any, ...]:
        endpoints = tuple(
            sorted(
                (
                    (event.source_ip, event.source_port),
                    (event.destination_ip, event.destination_port),
                )
            )
        )
        return (
            event.protocol,
            event.address_family,
            event.process_id,
            event.connection_id,
            endpoints,
        )

    @staticmethod
    def _event_fingerprint(event: KernelNetworkEvent) -> tuple[Any, ...]:
        return (
            event.provider_guid,
            event.event_id,
            event.version,
            event.timestamp,
            event.protocol,
            event.address_family,
            event.source_ip,
            event.destination_ip,
            event.source_port,
            event.destination_port,
            event.process_id,
            event.connection_id,
            event.byte_count,
            event.direction,
            event.lifecycle,
        )

    def add_event(self, event: KernelNetworkEvent) -> EtwAggregationResult:
        if (
            event.direction is None
            and event.byte_count is not None
        ) or (
            event.direction is not None
            and (
                type(event.byte_count) is not int
                or event.byte_count < 0
                or event.byte_count >= 1 << 32
            )
        ):
            raise ValueError("ETW byte count and direction are inconsistent.")
        key = self._flow_key(event)
        fingerprint = self._event_fingerprint(event)
        with self._lock:
            if fingerprint in self._recent_events:
                self.duplicate_event_count += 1
                return EtwAggregationResult(accepted=False, duplicate=True)

            state = self._flows.get(key)
            if state is None and len(self._flows) >= self.max_active_flows:
                self.dropped_event_count += 1
                return EtwAggregationResult(accepted=False, dropped=True)

            if state is None:
                endpoints = key[-1]
                state = _EtwFlowState(
                    protocol=event.protocol,
                    address_family=event.address_family,
                    endpoint_a=endpoints[0],
                    endpoint_b=endpoints[1],
                    process_id=event.process_id,
                    connection_id=event.connection_id,
                    first_seen=event.timestamp,
                    last_seen=event.timestamp,
                )
                self._flows[key] = state

            self._remember_event(fingerprint)
            if event.timestamp < state.last_seen:
                state.out_of_order_event_count += 1
            state.first_seen = min(state.first_seen, event.timestamp)
            state.last_seen = max(state.last_seen, event.timestamp)
            state.observed_event_count += 1

            if event.direction is ByteDirection.SENT:
                if event.byte_count is None:
                    raise ValueError("A sent ETW event must include its byte count.")
                state.bytes_sent = (
                    (state.bytes_sent if state.bytes_sent is not None else 0)
                    + event.byte_count
                )
            elif event.direction is ByteDirection.RECEIVED:
                if event.byte_count is None:
                    raise ValueError("A received ETW event must include its byte count.")
                state.bytes_received = (
                    (state.bytes_received if state.bytes_received is not None else 0)
                    + event.byte_count
                )

            if event.lifecycle is LifecycleEvent.ESTABLISHED:
                if state.established_at is None:
                    state.established_at = event.timestamp
                else:
                    state.established_at = min(state.established_at, event.timestamp)
            elif event.lifecycle is LifecycleEvent.CLOSED:
                state.closed_at = (
                    event.timestamp
                    if state.closed_at is None
                    else max(state.closed_at, event.timestamp)
                )

            self.accepted_event_count += 1
            if event.lifecycle is LifecycleEvent.CLOSED:
                self._flows.pop(key, None)
                return EtwAggregationResult(
                    accepted=True, completed_flow=self._snapshot(state)
                )
            return EtwAggregationResult(accepted=True)

    def _remember_event(self, fingerprint: tuple[Any, ...]) -> None:
        self._recent_events[fingerprint] = None
        self._recent_events.move_to_end(fingerprint)
        while len(self._recent_events) > self.max_deduplication_entries:
            self._recent_events.popitem(last=False)

    def flush_expired(self, current_time: datetime) -> list[EtwFlowSnapshot]:
        if current_time.tzinfo is None:
            raise ValueError("ETW flow flush time must be timezone-aware.")
        now = current_time.astimezone(timezone.utc)
        with self._lock:
            expired_keys = []
            for key, state in self._flows.items():
                timeout = (
                    self.udp_idle_timeout_sec
                    if state.protocol == "UDP"
                    else self.tcp_idle_timeout_sec
                )
                if now >= state.last_seen and (now - state.last_seen).total_seconds() >= timeout:
                    expired_keys.append(key)
            expired = [self._flows.pop(key) for key in expired_keys]
        return [self._snapshot(state) for state in expired]

    @staticmethod
    def _snapshot(state: _EtwFlowState) -> EtwFlowSnapshot:
        quality: list[str] = []
        if state.protocol == "TCP":
            if state.established_at is None:
                quality.append("established_event_not_observed")
            if state.closed_at is None:
                quality.append("close_event_not_observed")
            if (
                state.established_at is not None
                and state.closed_at is not None
                and state.closed_at < state.established_at
            ):
                quality.append("lifecycle_timestamps_out_of_order")
        if state.bytes_sent is None and state.bytes_received is None:
            quality.append("no_byte_events_observed")
        if state.out_of_order_event_count:
            quality.append("out_of_order_events_observed")
        return EtwFlowSnapshot(
            protocol=state.protocol,
            address_family=state.address_family,
            endpoint_a_ip=state.endpoint_a[0],
            endpoint_a_port=state.endpoint_a[1],
            endpoint_b_ip=state.endpoint_b[0],
            endpoint_b_port=state.endpoint_b[1],
            process_id=state.process_id,
            connection_id=state.connection_id,
            first_seen=state.first_seen,
            last_seen=state.last_seen,
            bytes_sent=state.bytes_sent,
            bytes_received=state.bytes_received,
            established_at=state.established_at,
            closed_at=state.closed_at,
            observed_event_count=state.observed_event_count,
            out_of_order_event_count=state.out_of_order_event_count,
            data_quality=tuple(quality),
        )

    @property
    def active_flow_count(self) -> int:
        with self._lock:
            return len(self._flows)


@dataclass(frozen=True)
class EtwCollectorStatus:
    provider_available: bool | None
    schema_compatible: bool | None
    collector_state: str
    last_event_timestamp: datetime | None
    event_count: int
    invalid_event_count: int
    unsupported_event_count: int
    duplicate_event_count: int
    dropped_event_count: int
    flow_count: int
    reason: str | None


class EtwMetadataCollector:
    """Prototype processor; intentionally has no start/stop or session API."""

    def __init__(
        self,
        decoder: KernelNetworkEventDecoder | None = None,
        aggregator: EtwMetadataFlowAggregator | None = None,
    ) -> None:
        self.decoder = decoder or KernelNetworkEventDecoder()
        self.aggregator = aggregator or EtwMetadataFlowAggregator()
        self._lock = threading.Lock()
        self._provider_available: bool | None = None
        self._schema_compatible: bool | None = None
        self._last_event_timestamp: datetime | None = None
        self._event_count = 0
        self._invalid_event_count = 0
        self._unsupported_event_count = 0
        self._reason = "ETW session creation is not implemented in this prototype."

    def process_decoded_record(
        self, record: TdhDecodedRecord
    ) -> EtwAggregationResult | None:
        try:
            event = self.decoder.decode(record)
        except UnsupportedEtwEventError as exc:
            with self._lock:
                self._unsupported_event_count += 1
                if exc.schema_compatible is not None:
                    self._schema_compatible = exc.schema_compatible
            return None
        except EtwDecodeError as exc:
            with self._lock:
                self._invalid_event_count += 1
                if exc.schema_compatible is not None:
                    self._schema_compatible = exc.schema_compatible
            return None

        result = self.aggregator.add_event(event)
        with self._lock:
            self._provider_available = True
            self._schema_compatible = True
            self._last_event_timestamp = (
                event.timestamp
                if self._last_event_timestamp is None
                else max(self._last_event_timestamp, event.timestamp)
            )
            self._event_count += 1
        return result

    def get_status(self) -> EtwCollectorStatus:
        with self._lock:
            return EtwCollectorStatus(
                provider_available=self._provider_available,
                schema_compatible=self._schema_compatible,
                collector_state="not_started",
                last_event_timestamp=self._last_event_timestamp,
                event_count=self._event_count,
                invalid_event_count=self._invalid_event_count,
                unsupported_event_count=self._unsupported_event_count,
                duplicate_event_count=self.aggregator.duplicate_event_count,
                dropped_event_count=self.aggregator.dropped_event_count,
                flow_count=self.aggregator.active_flow_count,
                reason=self._reason,
            )
