# Windows interface-counter telemetry prototype

`backend/app/services/windows_interface_telemetry.py` is a read-only collector
for manually polling cumulative Windows interface counters. It is not connected
to the database, ETW, packet capture, or model pipeline. It is exposed only
through the opt-in, authenticated, process-local session wrapper
(`windows_interface_telemetry_session.py`) described in
[Opt-in Live Monitoring integration](#opt-in-live-monitoring-integration).
Constructing the collector creates no worker or trace; `poll_once()` is the
only operation that reads counters, and `stop()` clears its in-memory baselines.

## Data source and fields

The Windows implementation calls the documented IP Helper `GetIfTable2` API
and releases its returned allocation with `FreeMibTable`. It validates the
expected x64 `MIB_IF_ROW2` layout before loading the API.

For each interface row, the prototype retains only:

- Interface GUID and index, optional interface alias, and operational status.
- Cumulative received/sent octets.
- Cumulative received/sent unicast and non-unicast packet counts.
- Received unknown-protocol, error and discard counts; sent error and discard
  counts.
- UTC observation time and monotonic interval timing.

The native structure also contains fields not retained by the prototype,
including physical addresses, interface descriptions, link speeds, and
per-packet or per-connection information. It does not collect payloads,
addresses, process IDs, credentials, or application data.

Counters describe traffic at an interface, not a connection, process, IP
protocol, or remote peer. Windows may expose physical, virtual, loopback, and
tunnel interfaces with overlapping traffic; do not sum their values and call
the result a unique machine-wide total. Adapter/driver counter semantics and
offload behavior can also affect interpretation.

## Cumulative values and interval measurements

The first successful sample is a `baseline` and has no delta or rate. Later
samples produce interval deltas only when the elapsed monotonic time is
positive and every tracked counter is nondecreasing. Octets-per-second is
calculated only from the actual octet delta and elapsed time. Packet deltas
remain packet counts; no packet sizes, rates, TCP flags, or flow durations are
invented.

If any counter decreases, the sample is labeled `counter_reset_or_wrap` and
all deltas and rates are omitted. The new values become the next baseline.
This intentionally does not guess whether the decrease was a reset or a
counter wrap. The minimum poll interval defaults to one second. State is
bounded to 256 interfaces by default; partial reads do not evict prior
baselines or imply that an unobserved interface disappeared. Malformed,
duplicate, truncated, and failed reads are surfaced through status and never
reported as a complete snapshot.

## Health and feature boundary

Health reports the source identity `windows_interface_counters`, collector
state, API and permission status, latest poll and latest complete poll,
poll/error/data-quality counts, interface count, and a sanitized reason or
error code. The collector does not run until explicitly polled. It has no
start/stop thread lifecycle; `stop()` prevents later polls and clears
baselines.

These are interface-counter measurements, not endpoint snapshots, ETW events,
Scapy flows, or the existing 12-feature live model. They lack per-flow tuple,
direction-by-flow, packet-size, duration, and flag data. Do not adapt them to
the existing model. Any future model use requires a separately defined schema,
representative interface-counter training data, and an independently
validated inference path.

## Live verification and limitations

On 2026-12-20, the Python collector was run directly in the current
non-elevated Windows environment for three read-only snapshots, about two
seconds apart. All three returned complete snapshots of 43 interface rows;
the first produced baselines and the next two produced measured intervals.
The latter polls observed positive incoming and outgoing octet and packet
deltas on six rows each. Rates varied between intervals, as expected. The
verification did not generate traffic, print or persist raw counter values,
or print interface identities.

The snapshots reported 23 operationally-up rows, 15 down rows, and 5
not-present rows. A separate read-only native metadata query classified the
43 rows by documented interface type: 17 Ethernet, 2 PPP, 1 software
loopback, 16 Wi-Fi, and 7 tunnel rows. The OS hardware-interface flag marked
one row as hardware-backed and up; 22 up rows were not marked hardware-backed.
These are per-row classifications, not a recommendation to add their
counters. Virtual, tunnel, loopback, and adapter-layer counters can overlap.
The collector currently does not retain interface type or hardware flags in
its public sample, so it cannot yet select and label a primary physical
interface on its own.

This confirms the Python binding, row parsing, counter deltas, and rates work
in this account and environment; it does not establish accuracy on every
driver, adapter, or Windows configuration, nor attribute observed changes to
a particular user activity. Packet rates can be derived per row from the
unicast plus non-unicast packet deltas divided by the recorded interval.
Do not sum rates across rows or present them as unique machine-wide traffic.
Automated tests use controlled structures and mocked API responses only.
TCP/UDP protocol statistics APIs provide global protocol counters rather than
per-flow byte counts. TCP extended statistics can expose some per-connection
counters, but are disabled by default; enabling them is outside this
prototype and is not a least-privilege assumption. The existing ETW
Kernel-Network prototype remains separate and has not been started.

## Opt-in Live Monitoring integration

The authenticated monitoring API exposes a separate, process-local polling
session:

- `GET /api/monitoring/windows-interface-telemetry/interfaces` reads a bounded
  interface inventory. It returns sanitized labels, operational status, and
  random process-local selection IDs; it does not return GUIDs, IP addresses,
  or MAC addresses.
- `POST /api/monitoring/windows-interface-telemetry/start` starts polling only
  after an authorized user explicitly selects an operational interface.
- `GET /api/monitoring/windows-interface-telemetry/latest` returns cached
  health and the latest selected-interface measurement. It does not initiate a
  poll.
- `POST /api/monitoring/windows-interface-telemetry/stop` stops the worker and
  clears its collector baselines. Application shutdown also requests cleanup.

There is at most one active worker per application process. It polls every two
seconds by default, while the collector enforces a one-second minimum interval.
The response contains rates only for a valid measured interval; baseline,
counter reset/wrap, missing interface, disconnected interface, partial
snapshot, and failed poll states do not present rates as zero. Packet rates
derive from unicast plus non-unicast packet deltas divided by elapsed time.
No telemetry is persisted, combined across interfaces, or sent to inference.

The Live Monitoring page keeps this panel separate from packet capture,
simulation, endpoint snapshots, and ML inference. A multi-worker server has
one independent session limit per worker process; this is not a cross-process
singleton. The panel reports interface-level counters, not per-flow or
packet-payload monitoring.

Official references:

- [GetIfTable2](https://learn.microsoft.com/en-us/windows/win32/api/netioapi/nf-netioapi-getiftable2)
- [MIB_IF_ROW2](https://learn.microsoft.com/en-us/windows/win32/api/netioapi/ns-netioapi-mib_if_row2)
- [FreeMibTable](https://learn.microsoft.com/en-us/windows/win32/api/netioapi/nf-netioapi-freemibtable)
- [Get-NetAdapterStatistics](https://learn.microsoft.com/en-us/powershell/module/netadapter/get-netadapterstatistics)
- [GetTcpStatisticsEx](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-gettcpstatisticsex)
- [GetUdpStatisticsEx](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-getudpstatisticsex)
- [SetPerTcpConnectionEStats](https://learn.microsoft.com/en-us/windows/win32/api/iphlpapi/nf-iphlpapi-setpertcpconnectionestats)
