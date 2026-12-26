import { useState } from 'react';
import { AlertTriangle, Info, RefreshCw, Server } from 'lucide-react';
import { api } from '../services/api';
import { EndpointSnapshotRecord, EndpointSnapshotResponse } from '../types';

function endpointAddress(
  address: string | null,
  port: number | null,
  scopeId: number | null,
): string {
  if (address === null || port === null) return 'Not available';
  if (!address.includes(':')) return `${address}:${port}`;
  const scopedAddress = scopeId === null ? address : `${address}%${scopeId}`;
  return `[${scopedAddress}]:${port}`;
}

function tcpStateLabel(state: number | null): string {
  const states: Record<number, string> = {
    1: 'Closed',
    2: 'Listen',
    3: 'SYN sent',
    4: 'SYN received',
    5: 'Established',
    6: 'FIN wait 1',
    7: 'FIN wait 2',
    8: 'Close wait',
    9: 'Closing',
    10: 'Last ACK',
    11: 'Time wait',
    12: 'Delete TCB',
  };
  return state === null ? 'Unavailable' : states[state] || `State ${state}`;
}

function stateLabel(status: EndpointSnapshotResponse['status']): string {
  if (status === 'complete') return 'Complete snapshot';
  if (status === 'partial') return 'Partial snapshot';
  if (status === 'unsupported') return 'Unsupported on this system';
  return 'Snapshot unavailable';
}

function EndpointTable({
  records,
  protocol,
  emptyMessage,
}: {
  records: EndpointSnapshotRecord[];
  protocol: 'TCP' | 'UDP';
  emptyMessage: string;
}) {
  return (
    <div className="space-y-2">
      <div className="flex items-center justify-between">
        <h3 className="font-semibold text-cyber-textMain">{protocol} endpoints</h3>
        <span className="text-xs text-cyber-textMuted">{records.length} shown</span>
      </div>
      <div className="overflow-x-auto rounded-lg border border-cyber-border">
        <table className="w-full min-w-[620px] text-left text-xs">
          <thead className="bg-cyber-bg text-[10px] uppercase text-cyber-textMuted">
            <tr>
              <th className="px-3 py-2.5">Local endpoint</th>
              <th className="px-3 py-2.5">Remote endpoint</th>
              {protocol === 'TCP' && <th className="px-3 py-2.5">State</th>}
              <th className="px-3 py-2.5">Process ID</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-cyber-border font-mono">
            {records.length === 0 ? (
              <tr>
                <td
                  colSpan={protocol === 'TCP' ? 4 : 3}
                  className="px-3 py-6 text-center font-sans text-cyber-textMuted"
                >
                  {emptyMessage}
                </td>
              </tr>
            ) : (
              records.map((record, index) => (
                <tr
                  key={`${record.address_family}-${record.process_id}-${record.local_address}-${record.local_port}-${record.remote_address}-${record.remote_port}-${index}`}
                  className="text-cyber-textMain"
                >
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    {endpointAddress(
                      record.local_address,
                      record.local_port,
                      record.local_scope_id,
                    )}
                  </td>
                  <td className="px-3 py-2.5 whitespace-nowrap">
                    {protocol === 'UDP'
                      ? 'Not provided by Windows endpoint table'
                      : endpointAddress(
                          record.remote_address,
                          record.remote_port,
                          record.remote_scope_id,
                        )}
                  </td>
                  {protocol === 'TCP' && (
                    <td className="px-3 py-2.5 whitespace-nowrap">
                      {tcpStateLabel(record.tcp_state)}
                    </td>
                  )}
                  <td className="px-3 py-2.5">
                    {record.process_id === null ? 'Unavailable' : record.process_id}
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export function EndpointSnapshotPanel() {
  const [snapshot, setSnapshot] = useState<EndpointSnapshotResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  const refreshSnapshot = async () => {
    setLoading(true);
    setErrorMessage(null);
    setSnapshot(null);
    try {
      setSnapshot(await api.requestEndpointSnapshot());
    } catch (error) {
      setErrorMessage(
        error instanceof Error
          ? error.message
          : 'Unable to request a Windows endpoint snapshot.',
      );
    } finally {
      setLoading(false);
    }
  };

  const isComplete = snapshot?.status === 'complete';
  const emptyMessage = isComplete
    ? 'No endpoints were present in this snapshot.'
    : 'No endpoint rows are available for this table.';

  return (
    <section
      aria-labelledby="endpoint-snapshot-title"
      className="space-y-5 rounded-xl border border-cyan-700/40 bg-cyber-surface p-6 shadow-card"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <div className="mb-1 flex items-center gap-2">
            <Server className="h-5 w-5 text-cyan-400" />
            <h2
              id="endpoint-snapshot-title"
              className="text-lg font-semibold text-cyber-textMain"
            >
              Windows Endpoint Snapshot
            </h2>
          </div>
          <p className="max-w-3xl text-xs text-cyber-textMuted">
            Manually read current TCP connections and UDP local endpoints from the
            machine running the backend. This is separate from packet capture,
            continuous monitoring, and model inference. No packet payloads are read.
          </p>
        </div>
        <button
          type="button"
          onClick={refreshSnapshot}
          disabled={loading}
          className="inline-flex shrink-0 items-center justify-center gap-2 rounded-lg border border-cyan-600/50 bg-cyan-950/50 px-4 py-2 text-sm font-semibold text-cyan-200 transition-colors hover:bg-cyan-900/60 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
          {loading ? 'Reading snapshot…' : 'Refresh Snapshot'}
        </button>
      </div>

      <div className="flex items-start gap-2 rounded-lg border border-amber-700/50 bg-amber-950/30 p-3 text-xs text-amber-100">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
        <p>
          Snapshots are point-in-time reads. Short-lived connections may start and
          end between refreshes and therefore be missed. A row missing from a later
          snapshot does not establish when or why a connection ended.
        </p>
      </div>

      {loading && (
        <p role="status" className="text-sm text-cyan-200">
          Reading Windows endpoint tables…
        </p>
      )}

      {errorMessage && (
        <div
          role="alert"
          className="rounded-lg border border-red-700/60 bg-red-950/40 p-3 text-sm text-red-200"
        >
          Endpoint snapshot request failed: {errorMessage}
        </div>
      )}

      {!snapshot && !loading && !errorMessage && (
        <p className="text-sm text-cyber-textMuted">
          No snapshot requested yet. Select Refresh Snapshot to read the current
          endpoint tables.
        </p>
      )}

      {snapshot && (
        <div aria-live="polite" className="space-y-4">
          <div
            className={`flex flex-col gap-2 rounded-lg border p-3 text-xs sm:flex-row sm:items-center sm:justify-between ${
              snapshot.status === 'complete'
                ? 'border-emerald-700/50 bg-emerald-950/30 text-emerald-200'
                : snapshot.status === 'unsupported' || snapshot.status === 'partial'
                  ? 'border-amber-700/50 bg-amber-950/30 text-amber-100'
                  : 'border-red-700/50 bg-red-950/30 text-red-200'
            }`}
          >
            <div className="font-semibold">{stateLabel(snapshot.status)}</div>
            <div>
              {snapshot.collected_at
                ? `${snapshot.status === 'failed' ? 'Attempted' : 'Collected'} ${new Date(snapshot.collected_at).toLocaleString()}`
                : 'No collection timestamp available'}
              {' · '}
              {snapshot.collection_duration_ms.toFixed(2)} ms
            </div>
          </div>

          {snapshot.diagnostics.reason && (
            <p className="text-xs text-cyber-textMuted">
              {snapshot.diagnostics.reason}
            </p>
          )}

          {snapshot.status === 'partial' && (
            <p className="text-xs text-amber-200">
              Rows below are only those returned by readable tables. Unavailable or
              truncated tables are not complete snapshots.
            </p>
          )}

          {snapshot.status === 'unsupported' && (
            <div className="flex items-start gap-2 rounded-lg border border-slate-700 bg-cyber-bg p-3 text-xs text-cyber-textMuted">
              <Info className="mt-0.5 h-4 w-4 shrink-0" />
              <p>
                Endpoint snapshots require the backend to run on Windows with the
                supported IP Helper APIs available. No simulated endpoint data is
                substituted.
              </p>
            </div>
          )}

          {snapshot.status !== 'unsupported' && snapshot.status !== 'failed' && (
            <>
              <EndpointTable
                records={snapshot.tcp_endpoints}
                protocol="TCP"
                emptyMessage={emptyMessage}
              />
              <EndpointTable
                records={snapshot.udp_endpoints}
                protocol="UDP"
                emptyMessage={emptyMessage}
              />
              <p className="text-[11px] text-cyber-textMuted">
                UDP endpoint tables report local address, port, and owning process
                only; they do not identify remote peers.
              </p>
            </>
          )}

          {snapshot.status === 'failed' && (
            <div className="rounded-lg border border-red-700/50 bg-red-950/30 p-3 text-xs text-red-200">
              No endpoint table could be read. No endpoint data is shown as a
              substitute.
            </div>
          )}

          {snapshot.status !== 'unsupported' && (
            <div className="space-y-1 text-[11px] text-cyber-textMuted">
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                <span>TCP rows: {snapshot.tcp_endpoints.length}</span>
                <span>UDP rows: {snapshot.udp_endpoints.length}</span>
                <span>Dropped rows: {snapshot.diagnostics.dropped_record_count}</span>
              </div>
              <div className="flex flex-wrap gap-x-4 gap-y-1">
                {Object.entries(snapshot.table_status).map(([table, tableState]) => (
                  <span key={table}>
                    {table.replace('_', ' ')}: {tableState}
                  </span>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
