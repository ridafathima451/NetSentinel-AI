# Windows endpoint snapshot collector

`backend/app/services/endpoint_snapshot_collector.py` provides manually requested
metadata snapshots via the documented Windows IP Helper APIs. It does not start
a trace, capture packets, open processes, or spawn commands. The authenticated
monitoring API is its only application integration and calls `poll_once()` only
when a user requests a snapshot.

## Collected fields

The collector queries `GetExtendedTcpTable` with owner-PID tables for IPv4 and
IPv6, and `GetExtendedUdpTable` with owner-PID tables for IPv4 and IPv6.

| Protocol | Observed from the API |
| --- | --- |
| TCP | Address family, local and remote addresses and ports, TCP state, owning PID |
| UDP | Address family, local address and port, owning PID |

IPv6 scope IDs are preserved. A TCP listener has no remote peer in its row.
UDP has no remote peer in these endpoint tables; none is inferred. The API
returns a PID field, which is preserved as reported.

These are endpoint snapshots, not packet or flow telemetry. They do not provide
connection IDs, reliable connection creation timestamps, interface identity,
byte or packet counts, packet sizes, payloads, or TCP flags. A row absent from a
later complete snapshot is reported with change type `disappeared`; this is not
proof of when or why a connection ended. Short-lived
connections between polls can be missed, and tuple/PID reuse can be ambiguous.

## Operation and limits

The collector is manually polled and has no background thread. Its default
minimum interval is one second. It tracks at most 5,000 rows for each of the
four protocol/family tables, for a maximum of 20,000 tracked endpoints. Native
table allocations are capped at 8 MiB. Truncation, malformed rows, permission
errors, unsupported APIs, and incomplete reads are reflected in health status.
When a table is incomplete or unavailable, prior rows for that table are kept
and no disappearance changes are emitted from that table.

The status identifies its source as `endpoint_snapshot`, reports observed TCP
and UDP endpoint counts, poll/error/data-quality counters, the last poll and
last fully successful poll, and per-table error codes. A successful module
import or construction is not runtime verification. An actual caller should
surface a failed or partial status rather than describe it as packet monitoring.

The endpoint records intentionally have no packet/byte feature fields and must
not be sent to the ETW schema, Scapy flow records, or the existing 12-feature
model. They would require a separately defined and trained model if used for
classification.

## Authenticated API and frontend

The monitoring API exposes a manually invoked `POST /api/monitoring/endpoint-snapshot`
endpoint. It uses the application's authenticated-user dependency and shared
heavy-request concurrency limit. The collector also enforces its one-second
minimum interval. The endpoint returns at most 1,000 entries for each of the
four protocol/family tables (4,000 total); no request body is required or consumed, and
snapshots are not written to any database or external service.

The response identifies the source as `endpoint_snapshot` and distinguishes
`complete`, `partial`, `failed`, and `unsupported` results. Per-table status and
sanitized diagnostic codes allow clients to avoid presenting partial data as a
complete snapshot. Permission and API failures do not expose raw operating
system messages. The monitoring page presents this as a separate Windows
Endpoint Snapshot panel, not as packet capture, continuous monitoring, or model
inference.

Endpoint records remain separate from the ETW schema, Scapy flow records, and
existing 12-feature model. Do not adapt them into packet-flow event types that
require packet counts, bytes, or flow features.

## Runtime and permission notes

The code uses the Windows IP Helper owner-PID table APIs and does not request
administrator access or change permissions. The APIs return the operating
system's current endpoint tables, not a continuous event stream. Successful
read-only `Get-NetTCPConnection` and `Get-NetUDPEndpoint` queries in the current
non-elevated environment support feasibility, but do not prove that every
Windows account, endpoint, or security policy will permit access. Isolated
tests cover the API response contract and mocked table decoding; the
Python-to-Windows API binding has not been runtime-verified by these tests.

Official API references:

- [GetExtendedTcpTable](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-getextendedtcptable)
- [GetExtendedUdpTable](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-getextendedudptable)
- [MIB_TCPROW_OWNER_PID](https://learn.microsoft.com/en-us/windows/win32/api/tcpmib/ns-tcpmib-mib_tcprow_owner_pid)
- [MIB_TCP6ROW_OWNER_PID](https://learn.microsoft.com/en-us/windows/win32/api/tcpmib/ns-tcpmib-mib_tcp6row_owner_pid)
- [MIB_UDPROW_OWNER_PID](https://learn.microsoft.com/en-us/windows/win32/api/udpmib/ns-udpmib-mib_udprow_owner_pid)
- [MIB_UDP6ROW_OWNER_PID](https://learn.microsoft.com/en-us/windows/win32/api/udpmib/ns-udpmib-mib_udp6row_owner_pid)
