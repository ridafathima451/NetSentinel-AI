import { useEffect, useState } from 'react';
import { Activity, AlertTriangle, RefreshCw, Square, Wifi } from 'lucide-react';
import { api } from '../services/api';
import {
  WindowsTelemetryInterface,
  WindowsTelemetryInterfaceListResponse,
  WindowsTelemetryMeasurement,
  WindowsTelemetrySession,
} from '../types';

function formatRate(value: number | null, unit: 'bytes' | 'packets'): string {
  if (value === null || !Number.isFinite(value)) return 'Unavailable';
  return `${value.toFixed(2)} ${unit === 'bytes' ? 'bytes/s' : 'packets/s'}`;
}

function measuredRate(
  measurement: WindowsTelemetryMeasurement | null | undefined,
  key:
    | 'incoming_bytes_per_second'
    | 'outgoing_bytes_per_second'
    | 'incoming_packets_per_second'
    | 'outgoing_packets_per_second',
): number | null {
  if (measurement?.measurement_status !== 'measured') return null;
  return measurement[key];
}

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export function WindowsInterfaceTelemetryPanel() {
  const [inventory, setInventory] =
    useState<WindowsTelemetryInterfaceListResponse | null>(null);
  const [session, setSession] = useState<WindowsTelemetrySession | null>(null);
  const [selectedId, setSelectedId] = useState('');
  const [loading, setLoading] = useState(true);
  const [actionLoading, setActionLoading] = useState(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);

  useEffect(() => {
    let mounted = true;
    Promise.all([
      api.getWindowsTelemetryInterfaces(),
      api.getWindowsTelemetryLatest(),
    ])
      .then(([interfaces, latest]) => {
        if (!mounted) return;
        setInventory(interfaces);
        setSession(latest);
        setSelectedId(
          latest.selected_interface_id ||
            interfaces.interfaces.find((item) => item.selectable)?.interface_id ||
            '',
        );
      })
      .catch((error: unknown) => {
        if (mounted) {
          setErrorMessage(
            errorText(error, 'Unable to load Windows interface telemetry.'),
          );
        }
      })
      .finally(() => {
        if (mounted) setLoading(false);
      });

    return () => {
      mounted = false;
    };
  }, []);

  useEffect(() => {
    if (!session?.session_active) return undefined;
    let mounted = true;
    let timeout: ReturnType<typeof setTimeout> | undefined;
    const refreshLatest = async () => {
      try {
        const latest = await api.getWindowsTelemetryLatest();
        if (mounted) {
          setSession(latest);
          setErrorMessage(null);
        }
      } catch (error) {
        if (mounted) {
          setSession((current) =>
            current ? { ...current, latest_measurement: null } : current,
          );
          setErrorMessage(
            errorText(error, 'Unable to read the latest telemetry measurement.'),
          );
        }
      } finally {
        if (mounted) {
          timeout = setTimeout(
            refreshLatest,
            Math.max(1000, session.poll_interval_seconds * 1000),
          );
        }
      }
    };

    timeout = setTimeout(refreshLatest, session.poll_interval_seconds * 1000);
    return () => {
      mounted = false;
      if (timeout !== undefined) clearTimeout(timeout);
    };
  }, [session?.session_active, session?.poll_interval_seconds]);

  const refreshInterfaces = async () => {
    setLoading(true);
    setErrorMessage(null);
    try {
      const next = await api.getWindowsTelemetryInterfaces();
      setInventory(next);
      setSelectedId((current) =>
        next.interfaces.some((item) => item.interface_id === current && item.selectable)
          ? current
          : next.interfaces.find((item) => item.selectable)?.interface_id || '',
      );
    } catch (error) {
      setErrorMessage(errorText(error, 'Unable to list Windows interfaces.'));
    } finally {
      setLoading(false);
    }
  };

  const startSession = async () => {
    if (!selectedId) return;
    setActionLoading(true);
    setErrorMessage(null);
    try {
      setSession(await api.startWindowsTelemetry(selectedId));
    } catch (error) {
      setErrorMessage(errorText(error, 'Unable to start interface telemetry.'));
      try {
        setSession(await api.getWindowsTelemetryLatest());
      } catch {
        // Keep the actionable start error if the follow-up status read also fails.
      }
    } finally {
      setActionLoading(false);
    }
  };

  const stopSession = async () => {
    setActionLoading(true);
    setErrorMessage(null);
    try {
      setSession(await api.stopWindowsTelemetry());
    } catch (error) {
      setErrorMessage(errorText(error, 'Unable to stop interface telemetry.'));
    } finally {
      setActionLoading(false);
    }
  };

  const active = session?.session_active === true;
  const measurement = session?.latest_measurement;
  const selectableInterfaces: WindowsTelemetryInterface[] =
    inventory?.interfaces || [];

  return (
    <section
      aria-labelledby="windows-interface-telemetry-title"
      className="space-y-5 rounded-xl border border-indigo-700/40 bg-cyber-surface p-6 shadow-card"
    >
      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
        <div>
          <div className="mb-1 flex items-center gap-2">
            <Activity className="h-5 w-5 text-indigo-300" />
            <h2
              id="windows-interface-telemetry-title"
              className="text-lg font-semibold text-cyber-textMain"
            >
              Windows Interface Telemetry
            </h2>
          </div>
          <p className="max-w-3xl text-xs text-cyber-textMuted">
            Windows Interface Telemetry — Interface-level measurements, not
            per-flow monitoring. Reads cumulative OS counters for one selected
            interface; it does not capture packets or feed the ML model.
          </p>
        </div>
        <div className="flex shrink-0 gap-2">
          <button
            type="button"
            onClick={refreshInterfaces}
            disabled={loading || active || actionLoading}
            className="inline-flex items-center gap-2 rounded-lg border border-cyber-border px-3 py-2 text-xs font-semibold text-cyber-textMuted hover:text-cyber-textMain disabled:cursor-not-allowed disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            Refresh interfaces
          </button>
          {active ? (
            <button
              type="button"
              onClick={stopSession}
              disabled={actionLoading}
              className="inline-flex items-center gap-2 rounded-lg bg-red-700 px-3 py-2 text-xs font-semibold text-white hover:bg-red-600 disabled:opacity-50"
            >
              <Square className="h-3.5 w-3.5" />
              {actionLoading ? 'Stopping...' : 'Stop telemetry'}
            </button>
          ) : (
            <button
              type="button"
              onClick={startSession}
              disabled={
                loading ||
                actionLoading ||
                !selectableInterfaces.some(
                  (item) => item.interface_id === selectedId && item.selectable,
                )
              }
              className="inline-flex items-center gap-2 rounded-lg bg-indigo-600 px-3 py-2 text-xs font-semibold text-white hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
            >
              <Activity className="h-3.5 w-3.5" />
              {actionLoading ? 'Starting...' : 'Start telemetry'}
            </button>
          )}
        </div>
      </div>

      <div className="flex items-start gap-2 rounded-lg border border-amber-700/50 bg-amber-950/30 p-3 text-xs text-amber-100">
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-300" />
        <p>
          Counters are reported for one interface only. Virtual and physical
          interface layers may overlap; values are never combined. They do not
          identify individual connections.
        </p>
      </div>

      {loading && (
        <p role="status" className="text-sm text-indigo-200">
          Loading Windows interface options...
        </p>
      )}

      {errorMessage && (
        <div
          role="alert"
          className="rounded-lg border border-red-700/60 bg-red-950/40 p-3 text-sm text-red-200"
        >
          Interface telemetry error: {errorMessage}
        </div>
      )}

      {!loading && inventory?.status === 'unsupported' && (
        <p className="rounded-lg border border-amber-700/50 bg-amber-950/30 p-3 text-sm text-amber-100">
          Windows interface telemetry is unsupported on the backend operating system.
          No simulated measurements are substituted.
        </p>
      )}

      {!loading && inventory?.status === 'unavailable' && (
        <p role="alert" className="rounded-lg border border-red-700/50 bg-red-950/30 p-3 text-sm text-red-200">
          {inventory.message || 'Windows interface counters are unavailable.'}
        </p>
      )}

      {!loading && inventory?.status === 'partial' && (
        <p className="rounded-lg border border-amber-700/50 bg-amber-950/30 p-3 text-sm text-amber-100">
          The interface inventory is incomplete. Refresh it before starting a session.
        </p>
      )}

      {!loading && inventory?.status === 'available' && selectableInterfaces.length === 0 && (
        <p className="rounded-lg border border-cyber-border bg-cyber-bg p-3 text-sm text-cyber-textMuted">
          No Windows interfaces are currently available.
        </p>
      )}

      {inventory?.status === 'available' && selectableInterfaces.length > 0 && (
        <div className="grid gap-3 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-end">
          <div>
            <label
              htmlFor="windows-telemetry-interface"
              className="mb-1.5 block text-xs font-medium text-cyber-textMuted"
            >
              Interface
            </label>
            <select
              id="windows-telemetry-interface"
              value={selectedId}
              disabled={active || actionLoading}
              onChange={(event) => setSelectedId(event.target.value)}
              className="w-full rounded-lg border border-cyber-border bg-cyber-bg px-3 py-2 text-sm text-cyber-textMain disabled:opacity-60"
            >
              {selectableInterfaces.map((item) => (
                <option
                  key={item.interface_id}
                  value={item.interface_id}
                  disabled={!item.selectable}
                >
                  {item.label} ({item.operational_status})
                </option>
              ))}
            </select>
          </div>
          <p className="text-[11px] text-cyber-textMuted">
            Poll interval: {session?.poll_interval_seconds ?? 2} seconds
          </p>
        </div>
      )}

      {session && (
        <div aria-live="polite" className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-cyber-border bg-cyber-bg/70 p-3 text-xs">
            <span className="inline-flex items-center gap-2 font-semibold text-cyber-textMain">
              <Wifi className="h-4 w-4 text-indigo-300" />
              Collector: {session.session_state.replace(/_/g, ' ')}
            </span>
            <span className="text-cyber-textMuted">
              Polls: {session.poll_count} · Poll errors: {session.poll_error_count}
              {session.selected_interface_status
                ? ` · Interface: ${session.selected_interface_status}`
                : ''}
            </span>
          </div>

          {session.message && (
            <p className="text-xs text-cyber-textMuted">{session.message}</p>
          )}
          {session.error_code && (
            <p className="text-xs text-amber-200">Status code: {session.error_code}</p>
          )}

          {active && !measurement && (
            <p className="text-sm text-cyber-textMuted">
              {session.selected_interface_available === false
                ? 'Selected interface is missing; waiting for a complete snapshot.'
                : session.selected_interface_status &&
                    session.selected_interface_status !== 'up'
                  ? `Selected interface is ${session.selected_interface_status}; rates are unavailable.`
                : 'No current measurement is available. The latest poll may have failed or returned incomplete data.'}
            </p>
          )}

          {measurement && (
            <>
              {measurement.measurement_status !== 'measured' && (
                <p className="rounded-lg border border-amber-700/50 bg-amber-950/30 p-3 text-xs text-amber-100">
                  {measurement.measurement_status === 'baseline'
                    ? 'Baseline collected. Rates will be available after a later valid interval.'
                    : measurement.measurement_status === 'counter_reset_or_wrap'
                      ? 'Counter decrease detected. Rates are unavailable until a new valid interval is collected.'
                      : 'Elapsed interval is invalid. Rates are unavailable.'}
                </p>
              )}
              <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
                <Metric
                  label="Incoming bandwidth"
                  value={formatRate(
                    measuredRate(measurement, 'incoming_bytes_per_second'),
                    'bytes',
                  )}
                />
                <Metric
                  label="Outgoing bandwidth"
                  value={formatRate(
                    measuredRate(measurement, 'outgoing_bytes_per_second'),
                    'bytes',
                  )}
                />
                <Metric
                  label="Incoming packet rate"
                  value={formatRate(
                    measuredRate(measurement, 'incoming_packets_per_second'),
                    'packets',
                  )}
                />
                <Metric
                  label="Outgoing packet rate"
                  value={formatRate(
                    measuredRate(measurement, 'outgoing_packets_per_second'),
                    'packets',
                  )}
                />
              </div>
              <div className="flex flex-wrap gap-x-5 gap-y-1 text-[11px] text-cyber-textMuted">
                <span>Selected interface: {measurement.interface_label}</span>
                <span>Operational status: {measurement.operational_status}</span>
                <span>
                  Latest poll: {new Date(measurement.observed_at).toLocaleString()}
                </span>
                <span>
                  Last valid measurement:{' '}
                  {session.last_successful_measurement_at
                    ? new Date(session.last_successful_measurement_at).toLocaleString()
                    : 'None yet'}
                </span>
                <span>
                  Interval:{' '}
                  {measurement.interval_seconds === null
                    ? 'Unavailable'
                    : `${measurement.interval_seconds.toFixed(2)} seconds`}
                </span>
              </div>
            </>
          )}

          {!active && session.session_state === 'stopped' && (
            <p className="text-sm text-cyber-textMuted">
              Telemetry is stopped. Start is always manual; no collection runs on page load.
            </p>
          )}
        </div>
      )}
    </section>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-lg border border-cyber-border bg-cyber-bg p-3">
      <div className="text-[11px] text-cyber-textMuted">{label}</div>
      <div className="mt-1 break-words font-mono text-sm font-semibold text-cyber-textMain">
        {value}
      </div>
    </div>
  );
}
