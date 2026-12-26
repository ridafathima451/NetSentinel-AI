# Windows ETW Metadata Prototype

## Status and scope

`backend/app/services/etw_collector.py` contains a metadata-only decoder and a
bounded flow aggregator for the locally inspected
`Microsoft-Windows-Kernel-Network` provider. It does not create, enable, open,
or consume an ETW trace session and is not connected to the monitoring routes.
Its status is always `not_started`; provider availability and schema
compatibility are unknown until a caller supplies a decoded record.

The current contract is based on the provider manifest installed on the
investigated Windows 11 build. It allowlists only version 0 of event IDs 10,
11, 13, 15, 26, 27, 29, 31, 42, 43, 58, and 59. Other event IDs and versions
are rejected. The selected events are:

| Event IDs | Protocol/family | Meaning |
| --- | --- | --- |
| 10, 11 | TCP/IPv4 | Bytes sent, bytes received |
| 13, 15 | TCP/IPv4 | Connection closed, established |
| 26, 27 | TCP/IPv6 | Bytes sent, bytes received |
| 29, 31 | TCP/IPv6 | Connection closed, established |
| 42, 43 | UDP/IPv4 | Bytes sent, bytes received |
| 58, 59 | UDP/IPv6 | Bytes sent, bytes received |

For these contracts, TDH schema validation requires the provider GUID, event ID
and version to match, and validates the input/output types of every property
the decoder reads. Integer fields use the observed `win:UInt16` or
`win:UInt32` types; ports require the `win:Port` output type; IPv4 addresses
require `win:UInt32` / `win:IPv4`; IPv6 addresses require `win:Binary` /
`win:IPv6`. The TDH reader reads only the needed property names. It does not
copy the event's raw user-data buffer into the application or request unrelated
properties such as TCP options.

## ETW-specific feature contract

### Directly observed

- Provider GUID, event ID, event version and normalized UTC event timestamp.
- IP version, TCP/UDP protocol, source/destination IP addresses and ports.
- Process ID and connection ID.
- Per-event byte size and OS-level sent/received direction for the allowlisted
  data events.
- TCP established/closed lifecycle timestamps when those events were observed.

Addresses and ports on each individual event reflect that event's tuple. The
aggregator canonicalizes the two endpoint pairs for correlation and reports
byte totals as `bytes_sent` and `bytes_received`, not as forward/backward
packet features.

### Derived, with explicit assumptions

- A flow key uses protocol, address family, process ID, connection ID and the
  canonical endpoint tuple. This reduces accidental correlation when a
  connection ID is reused.
- Byte totals sum observed ETW byte-size fields by the provider's sent/received
  event classification. These are observed ETW byte counts, not packet counts
  or packet lengths.
- `first_seen` and `last_seen` are the minimum and maximum timestamps among
  accepted events. They are an observed span, not a guaranteed complete
  connection duration.
- TCP flows expire after 900 seconds without an observed event if no close event
  arrives. UDP flows expire after the explicit 120-second idle timeout.
- Duplicate suppression is a bounded, best-effort exact-event fingerprint
  cache. It is not a guarantee of exactly-once ETW delivery.
- Flows retain quality indicators for missing TCP lifecycle events,
  out-of-order events and flows with no observed byte events.

### Unavailable; never synthesize

- Packet counts, forward/backward packet counts, packet rates, packet lengths,
  packet-length statistics, TCP SYN/ACK flag counts and interface identity.
- A complete or guaranteed connection duration, especially when collection
  starts mid-flow, events are lost, or UDP traffic has no lifecycle events.
- Any feature in the existing 12-feature live model schema that is not listed
  as directly observed above.

ETW snapshots are not compatible with the existing live model contract. Do not
pass these snapshots to existing model artifacts or fill unavailable features
with zeros. A future ETW detector requires a separately specified feature
contract and a representative, labeled ETW-derived training and evaluation
dataset. No model is trained or modified by this prototype.

## Bounds, counters and privacy

- Active flows and recent duplicate fingerprints have configurable finite
  limits; defaults are 5,000 active flows and 10,000 fingerprints.
- New flows are dropped when the active-flow limit is reached; existing flows
  continue to update. Dropped, duplicate, unsupported and invalid records have
  separate counters.
- No packet buffers, payload bytes, user IDs, application IDs, or unrelated
  event properties are read or retained. IP addresses, ports, process IDs and
  connection IDs remain sensitive metadata and require access controls and
  retention limits before production use.
- Schema incompatibility fails closed. The code does not fall back to Scapy,
  simulation, fabricated values or an existing model.

## Future integration boundary

1. A separately reviewed Windows service may own ETW session creation and
   real-time delivery. It must normalize ETW timestamps using the trace clock
   metadata before passing records to `TdhEventRecordReader`; this prototype
   does not guess the timestamp clock or start a session.
2. The service may pass only allowlisted, successfully decoded
   `TdhDecodedRecord` values to `EtwMetadataCollector`.
3. Authenticated ingestion, device identity, replay controls, rate limits,
   bounded queues and server-side retention belong in a later ingestion
   implementation; there is no remote ingestion in this prototype.
4. Continuous inference needs a separately trained and validated ETW feature
   model. Existing monitoring inference and start/stop routes are not changed.
5. Authenticated browser event streaming, reconnect behavior and stale-data
   handling remain future work; no browser integration is added here.

Before any runtime verification, the Windows collector will need an approved
ETW session identity (typically administrator or Performance Log Users
permissions), a build-specific provider/schema check, timestamp normalization,
loss-counter monitoring and a controlled test plan. This prototype neither
requests nor changes those permissions.
