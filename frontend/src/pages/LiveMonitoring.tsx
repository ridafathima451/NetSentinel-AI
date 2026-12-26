import React, { useState, useEffect, useRef, useCallback } from 'react';
import {
  Radio,
  Play,
  Square,
  Activity,
  ShieldAlert,
  Server,
  Zap,
  CheckCircle2,
  AlertTriangle,
  RefreshCw,
  Search,
  Wifi,
  Bot,
  Layers,
  ArrowRight,
} from 'lucide-react';
import {
  AreaChart,
  Area,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
  ResponsiveContainer,
} from 'recharts';
import { api, getMonitoringWebSocketUrl } from '../services/api';
import { getAccessToken } from '../auth';
import {
  MonitoringStatus,
  LiveFlowEvent,
  LiveAlertEvent,
  NetworkInterfaceItem,
  MonitoringPrerequisites,
  MonitoringSource,
  LiveTelemetryResponse,
  Alert,
} from '../types';
import { Badge } from '../components/Badge';
import { EndpointSnapshotPanel } from '../components/EndpointSnapshotPanel';
import { WindowsInterfaceTelemetryPanel } from '../components/WindowsInterfaceTelemetryPanel';

interface LiveMonitoringProps {
  onInvestigateAlert?: (alert: Alert) => void;
}

interface BandwidthPoint {
  time: string;
  bandwidth: number;
  packets: number;
}

function sourceLabel(source?: MonitoringSource): string {
  if (source === 'local_packet_capture') return 'Genuine local packet capture';
  if (source === 'simulation') return 'Synthetic simulation';
  if (!source) return 'Source not reported';
  return 'Offline';
}

export const LiveMonitoring: React.FC<LiveMonitoringProps> = ({ onInvestigateAlert }) => {
  // Mode selection & configuration
  const [activeTab, setActiveTab] = useState<'simulated' | 'live'>('simulated');
  const [scenario, setScenario] = useState<string>('mixed');
  const [speed, setSpeed] = useState<number>(5);
  const [selectedInterface, setSelectedInterface] = useState<string>('');

  // Status & Telemetry State
  const [status, setStatus] = useState<MonitoringStatus | null>(null);
  const [interfaces, setInterfaces] = useState<NetworkInterfaceItem[]>([]);
  const [prereqs, setPrereqs] = useState<MonitoringPrerequisites | null>(null);
  const [recentFlows, setRecentFlows] = useState<LiveFlowEvent[]>([]);
  const [recentAlerts, setRecentAlerts] = useState<LiveAlertEvent[]>([]);
  const [bandwidthHistory, setBandwidthHistory] = useState<BandwidthPoint[]>([]);

  // UI state
  const [actionLoading, setActionLoading] = useState<boolean>(false);
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [wsConnected, setWsConnected] = useState<boolean>(false);

  // Filters for live flow feed
  const [flowSearch, setFlowSearch] = useState<string>('');
  const [flowFilter, setFlowFilter] = useState<'ALL' | 'ANOMALIES_ONLY'>('ALL');

  // WebSocket ref
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Fetch initial configuration & host prerequisites
  const fetchStatusAndInterfaces = useCallback(async () => {
    try {
      const [statusRes, ifaceRes] = await Promise.all([
        api.getMonitoringStatus(),
        api.getMonitoringInterfaces(),
      ]);
      setStatus(statusRes);
      setPrereqs(ifaceRes.prerequisites);
      setInterfaces(ifaceRes.interfaces);
      if (ifaceRes.interfaces.length > 0 && !selectedInterface) {
        setSelectedInterface(ifaceRes.interfaces[0].id);
      }
    } catch (err: any) {
      console.error('Failed to load monitoring status:', err);
      setErrorMessage(err.message || 'Unable to connect to monitoring service');
    }
  }, [selectedInterface]);

  // Handle incoming telemetry payload
  const handleTelemetryUpdate = useCallback((telemetry: LiveTelemetryResponse) => {
    if (!telemetry) return;
    setStatus(telemetry);
    setRecentFlows(telemetry.recent_flows);
    setRecentAlerts(telemetry.recent_alerts);

    // Add point to bandwidth history chart
    const nowStr = new Date().toLocaleTimeString('en-US', {
      hour12: false,
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });

    setBandwidthHistory((prev) => {
      const newPt: BandwidthPoint = {
        time: nowStr,
        bandwidth: telemetry.bandwidth_kbps || 0,
        packets: telemetry.total_packets || 0,
      };
      const updated = [...prev, newPt];
      return updated.slice(-30); // Keep last 30 data points
    });
  }, []);

  // WebSocket connection lifecycle
  useEffect(() => {
    let isMounted = true;

    const connectWebSocket = async () => {
      try {
        const token = await getAccessToken();
        if (!isMounted) return;
        if (!token) throw new Error('Sign-in is required for monitoring telemetry.');
        const ws = new WebSocket(getMonitoringWebSocketUrl(), ['netsentinel-auth', token]);
        wsRef.current = ws;

        ws.onopen = () => {
          if (!isMounted) return;
          setWsConnected(true);
        };

        ws.onmessage = (event) => {
          if (!isMounted) return;
          try {
            const data = JSON.parse(event.data);
            if (data.type === 'INITIAL_STATE' || data.type === 'LIVE_TELEMETRY') {
              handleTelemetryUpdate(data.payload);
            } else if (data.type === 'MONITORING_STATUS') {
              setStatus((prev) => ({ ...(prev || {}), ...data.payload }));
            } else if (data.type === 'NEW_ALERT') {
              setRecentAlerts((prev) => [data.payload, ...prev.slice(0, 29)]);
            }
          } catch {
            // Ignore non-JSON ping/pong messages
          }
        };

        ws.onerror = () => {
          if (!isMounted) return;
          setWsConnected(false);
        };

        ws.onclose = () => {
          if (!isMounted) return;
          setWsConnected(false);
          // Try reconnecting after 3 seconds
          reconnectTimeoutRef.current = setTimeout(connectWebSocket, 3000);
        };
      } catch {
        if (isMounted) {
          setWsConnected(false);
          reconnectTimeoutRef.current = setTimeout(connectWebSocket, 4000);
        }
      }
    };

    connectWebSocket();

    Promise.all([
      api.getMonitoringStatus(),
      api.getMonitoringInterfaces(),
    ])
      .then(([statusRes, ifaceRes]) => {
        if (!isMounted) return;
        setStatus(statusRes);
        setPrereqs(ifaceRes.prerequisites);
        setInterfaces(ifaceRes.interfaces);
        if (ifaceRes.interfaces.length > 0) {
          setSelectedInterface((prev) => prev || ifaceRes.interfaces[0].id);
        }
      })
      .catch((err) => {
        if (!isMounted) return;
        console.error('Failed to load initial status:', err);
        setErrorMessage(err instanceof Error ? err.message : 'Monitoring service is unavailable.');
      });

    // Fallback polling every 2 seconds when WebSocket is offline or monitoring is running
    const pollingInterval = setInterval(() => {
      api.getMonitoringTelemetry()
        .then((res) => {
          if (isMounted) handleTelemetryUpdate(res);
        })
        .catch((err) => {
          if (isMounted) {
            setErrorMessage(err instanceof Error ? err.message : 'Backend is waking or unavailable; retrying.');
          }
        });
    }, 2000);

    return () => {
      isMounted = false;
      if (reconnectTimeoutRef.current) clearTimeout(reconnectTimeoutRef.current);
      clearInterval(pollingInterval);
      if (wsRef.current) {
        wsRef.current.close();
      }
    };
  }, [fetchStatusAndInterfaces, handleTelemetryUpdate]);

  // Simulation Start Handler
  const handleStartSimulation = async () => {
    setActionLoading(true);
    setErrorMessage(null);
    try {
      const res = await api.startSimulation({
        scenario,
        speed: Number(speed),
      });
      setStatus(res.status);
    } catch (err: any) {
      setErrorMessage(err.message || 'Failed to start simulation');
    } finally {
      setActionLoading(false);
    }
  };

  // Live Sniffing Start Handler
  const handleStartLive = async () => {
    if (!selectedInterface) {
      setErrorMessage('Please select a valid network interface for packet capture.');
      return;
    }
    setActionLoading(true);
    setErrorMessage(null);
    try {
      const res = await api.startLiveMonitoring({
        interface: selectedInterface,
      });
      setStatus(res.status);
    } catch (err: any) {
      setErrorMessage(err.message || 'Failed to start live monitoring');
    } finally {
      setActionLoading(false);
    }
  };

  // Stop Handler
  const handleStop = async () => {
    setActionLoading(true);
    setErrorMessage(null);
    try {
      const res = await api.stopMonitoring();
      setStatus(res.status);
    } catch (err: any) {
      setErrorMessage(err.message || 'Failed to stop monitoring');
    } finally {
      setActionLoading(false);
    }
  };

  const isRunning = status?.status === 'RUNNING';

  // Filtered flows for the streaming table
  const displayedFlows = recentFlows.filter((flow) => {
    if (flowFilter === 'ANOMALIES_ONLY' && flow.is_anomaly !== true) {
      return false;
    }
    if (!flowSearch) return true;
    const term = flowSearch.toLowerCase();
    return (
      flow.src_ip.toLowerCase().includes(term) ||
      flow.dst_ip.toLowerCase().includes(term) ||
      (flow.predicted_label || '').toLowerCase().includes(term) ||
      flow.protocol.toLowerCase().includes(term) ||
      String(flow.dst_port).includes(term)
    );
  });

  return (
    <div className="space-y-6">
      {/* Top Header Banner */}
      <div className="flex flex-col md:flex-row md:items-center md:justify-between gap-4 bg-cyber-surface border border-cyber-border rounded-xl p-6 shadow-card">
        <div>
          <div className="flex items-center space-x-3 mb-1">
            <div className="p-2.5 rounded-lg bg-blue-500/15 border border-blue-500/30 text-blue-400">
              <Radio className="w-6 h-6 animate-pulse" />
            </div>
            <div>
              <h1 className="text-2xl font-bold text-cyber-textMain tracking-tight">
                Real-Time Network Monitoring & Live Threat Feed
              </h1>
              <p className="text-sm text-cyber-textMuted">
                Local packet capture and simulation modes; detections are model-backed only when a compatible artifact is loaded
              </p>
            </div>
          </div>
        </div>

        {/* Status Indicators */}
        <div className="flex items-center space-x-3">
          {/* Engine Status */}
          <div
            className={`flex items-center space-x-2 px-3.5 py-1.5 rounded-full border text-xs font-semibold ${
              isRunning
                ? 'bg-emerald-950/80 border-emerald-600/50 text-emerald-300 shadow-glowGreen'
                : 'bg-slate-900 border-slate-700 text-slate-400'
            }`}
          >
            <span
              className={`w-2 h-2 rounded-full ${
                isRunning ? 'bg-emerald-400 animate-ping' : 'bg-slate-500'
              }`}
            />
            <span>{isRunning ? `STREAMING (${status?.mode.toUpperCase()})` : 'ENGINE IDLE'}</span>
          </div>

          {/* WebSocket Status */}
          <div
            className={`flex items-center space-x-1.5 px-3 py-1.5 rounded-full border text-xs font-medium ${
              wsConnected
                ? 'bg-blue-950/60 border-blue-700/50 text-blue-300'
                : 'bg-amber-950/60 border-amber-700/50 text-amber-300'
            }`}
            title={wsConnected ? 'Connected via WebSocket' : 'Polling HTTP fallback'}
          >
            <Wifi className="w-3.5 h-3.5" />
            <span>{wsConnected ? 'WebSocket Live' : 'Polling Fallback'}</span>
          </div>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border border-cyber-border bg-cyber-surface px-4 py-3 text-xs text-cyber-textMuted">
        <span>
          Source:{' '}
          <strong className="text-cyber-textMain">{sourceLabel(status?.source_type)}</strong>
          {status?.source_type === 'local_packet_capture' && status.interface
            ? ` · ${status.interface}`
            : ''}
        </span>
        <span>
          Detector:{' '}
          <strong className="text-cyber-textMain">
            {status?.detector_health?.status === 'ready'
              ? 'Model ready'
              : status?.detector_health?.status === 'error'
              ? 'Inference or model error'
              : 'Unavailable'}
          </strong>
        </span>
        {status?.detector_health?.reason && <span>{status.detector_health.reason}</span>}
        {status?.capture_health?.last_capture_at && (
          <span>
            Last captured packet: {status.capture_health.last_capture_at}
          </span>
        )}
        {status?.capture_health?.packets_dropped ? (
          <span className="text-amber-300">
            Dropped packets: {status.capture_health.packets_dropped}
          </span>
        ) : null}
      </div>

      {/* Error Banner */}
      {errorMessage && (
        <div className="p-4 rounded-xl bg-red-950/70 border border-red-700/60 text-red-200 flex items-start space-x-3 text-sm">
          <AlertTriangle className="w-5 h-5 text-red-400 shrink-0 mt-0.5" />
          <div className="flex-1">
            <span className="font-semibold">Monitoring Error: </span>
            {errorMessage}
          </div>
          <button
            onClick={() => setErrorMessage(null)}
            className="text-red-400 hover:text-red-300 text-xs uppercase font-bold"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Mode Control Card */}
      <div className="bg-cyber-surface border border-cyber-border rounded-xl p-6 shadow-card space-y-5">
        <div className="flex flex-col sm:flex-row sm:items-center justify-between border-b border-cyber-border pb-4 gap-3">
          <div className="flex items-center space-x-2">
            <Layers className="w-5 h-5 text-cyber-accent" />
            <h2 className="font-semibold text-cyber-textMain text-base">Traffic Source & Execution Mode</h2>
          </div>

          {/* Mode Switcher Buttons */}
          <div className="flex items-center bg-cyber-bg p-1 rounded-lg border border-cyber-border text-xs font-medium">
            <button
              onClick={() => setActiveTab('simulated')}
              disabled={isRunning}
              className={`px-4 py-2 rounded-md transition-all ${
                activeTab === 'simulated'
                  ? 'bg-blue-600 text-white font-semibold shadow-sm'
                  : 'text-cyber-textMuted hover:text-cyber-textMain'
              } ${isRunning ? 'opacity-60 cursor-not-allowed' : ''}`}
            >
              Simulated Traffic (Viva Demo Ready)
            </button>
            <button
              onClick={() => setActiveTab('live')}
              disabled={isRunning}
              className={`px-4 py-2 rounded-md transition-all flex items-center space-x-1.5 ${
                activeTab === 'live'
                  ? 'bg-purple-600 text-white font-semibold shadow-sm'
                  : 'text-cyber-textMuted hover:text-cyber-textMain'
              } ${isRunning ? 'opacity-60 cursor-not-allowed' : ''}`}
            >
              <span>Actual Hardware Capture (Scapy)</span>
              {prereqs && !prereqs.ready_for_live && (
                <span className="w-2 h-2 rounded-full bg-amber-400" title="Npcap/Admin check pending" />
              )}
            </button>
          </div>
        </div>

        {/* Tab 1: Simulated Traffic Controls */}
        {activeTab === 'simulated' && (
          <div className="space-y-4">
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div>
                <label className="block text-xs font-medium text-cyber-textMuted mb-1.5">
                  Attack & Traffic Scenario
                </label>
                <select
                  value={scenario}
                  onChange={(e) => setScenario(e.target.value)}
                  disabled={isRunning}
                  className="w-full bg-cyber-bg border border-cyber-border rounded-lg px-3 py-2 text-sm text-cyber-textMain focus:outline-none focus:border-blue-500 disabled:opacity-60"
                >
                  <option value="mixed">Mixed Scenario (Normal HTTP + Port Scan + Brute Force)</option>
                  <option value="port_scan">Targeted TCP Port Scan (SYN Probes on Common Ports)</option>
                  <option value="ssh_bruteforce">SSH Patator Authentication Flooding (Port 22)</option>
                  <option value="benign">Standard Legitimate Traffic (HTTP/HTTPS, DNS)</option>
                </select>
                <p className="text-[11px] text-cyber-textMuted mt-1">
                  Synthetic flow stream generating bidirectional conversations without kernel drivers.
                </p>
              </div>

              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <label className="text-xs font-medium text-cyber-textMuted">Traffic Flow Speed</label>
                  <span className="text-xs font-mono font-semibold text-blue-400">{speed} flows/sec</span>
                </div>
                <input
                  type="range"
                  min="1"
                  max="20"
                  step="1"
                  value={speed}
                  onChange={(e) => setSpeed(Number(e.target.value))}
                  disabled={isRunning}
                  className="w-full accent-blue-500 cursor-pointer disabled:opacity-60"
                />
                <div className="flex justify-between text-[10px] text-cyber-textMuted mt-1">
                  <span>1 flow/s (Slow)</span>
                  <span>10 flows/s (Medium)</span>
                  <span>20 flows/s (Fast)</span>
                </div>
              </div>

              <div className="flex flex-col justify-end">
                {isRunning ? (
                  <button
                    onClick={handleStop}
                    disabled={actionLoading}
                    className="w-full py-2.5 px-4 bg-red-600 hover:bg-red-700 text-white rounded-lg font-semibold text-sm transition-all flex items-center justify-center space-x-2 shadow-glowRed disabled:opacity-50"
                  >
                    <Square className="w-4 h-4" />
                    <span>{actionLoading ? 'Stopping...' : 'Stop Simulation Engine'}</span>
                  </button>
                ) : (
                  <button
                    onClick={handleStartSimulation}
                    disabled={actionLoading}
                    className="w-full py-2.5 px-4 bg-blue-600 hover:bg-blue-700 text-white rounded-lg font-semibold text-sm transition-all flex items-center justify-center space-x-2 shadow-glowBlue disabled:opacity-50"
                  >
                    <Play className="w-4 h-4" />
                    <span>{actionLoading ? 'Initializing...' : 'Start Real-Time Simulation'}</span>
                  </button>
                )}
              </div>
            </div>

            <div className="p-3 bg-cyber-bg/70 rounded-lg border border-cyber-border text-xs text-cyber-textMuted flex items-center justify-between">
              <span className="flex items-center space-x-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-400 shrink-0" />
                <span>
                  <strong>Zero-Driver Simulation Active:</strong> Perfect for demonstration. Aggregated into
                  5-tuple flow records matching the CIC-IDS2017 format expected by Random Forest & Isolation
                  Forest models.
                </span>
              </span>
              <span className="text-[11px] font-mono text-cyber-textMain">
                {status?.detector_health?.model_backed ? 'Active model:' : 'Detection status:'}{' '}
                {status?.detector_health?.model_backed ? status.model_name : 'Unavailable'}
              </span>
            </div>
          </div>
        )}

        {/* Tab 2: Actual Hardware Live Controls */}
        {activeTab === 'live' && (
          <div className="space-y-4">
            {/* Prerequisites Banner */}
            <div
              className={`p-4 rounded-xl border flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 ${
                prereqs?.ready_for_live
                  ? 'bg-emerald-950/30 border-emerald-700/50 text-emerald-200'
                  : 'bg-amber-950/30 border-amber-700/50 text-amber-200'
              }`}
            >
              <div className="flex items-start space-x-3 text-xs">
                {prereqs?.ready_for_live ? (
                  <CheckCircle2 className="w-5 h-5 text-emerald-400 shrink-0 mt-0.5" />
                ) : (
                  <AlertTriangle className="w-5 h-5 text-amber-400 shrink-0 mt-0.5" />
                )}
                <div>
                  <div className="font-semibold text-sm">
                    {prereqs?.ready_for_live
                      ? 'Live Packet Sniffing Ready'
                      : 'Hardware Packet Capture Notice'}
                  </div>
                  <div className="mt-1 text-cyber-textMuted">
                    {prereqs?.pcap_instructions ||
                      'Live packet capture requires Npcap on Windows and Administrator permissions.'}
                  </div>
                </div>
              </div>

              {!prereqs?.ready_for_live && (
                <button
                  onClick={() => setActiveTab('simulated')}
                  className="px-3.5 py-1.5 bg-blue-600 hover:bg-blue-700 text-white rounded-lg text-xs font-semibold shrink-0 transition-all shadow-sm"
                >
                  Switch to Simulation Mode
                </button>
              )}
            </div>

            {/* Interface Selection & Controls */}
            <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
              <div className="md:col-span-2">
                <div className="flex items-center justify-between mb-1.5">
                  <label className="text-xs font-medium text-cyber-textMuted">
                    Network Interface ({interfaces.length} detected)
                  </label>
                  <button
                    onClick={fetchStatusAndInterfaces}
                    className="text-[11px] text-blue-400 hover:text-blue-300 flex items-center space-x-1"
                  >
                    <RefreshCw className="w-3 h-3" />
                    <span>Rescan Adapters</span>
                  </button>
                </div>

                <select
                  value={selectedInterface}
                  onChange={(e) => setSelectedInterface(e.target.value)}
                  disabled={isRunning || interfaces.length === 0}
                  className="w-full bg-cyber-bg border border-cyber-border rounded-lg px-3 py-2 text-sm text-cyber-textMain focus:outline-none focus:border-purple-500 disabled:opacity-60"
                >
                  {interfaces.map((iface) => (
                    <option key={iface.id} value={iface.id}>
                      {iface.name} — {iface.description} ({iface.ip})
                    </option>
                  ))}
                </select>
                <p className="text-[11px] text-cyber-textMuted mt-1">
                  Packets captured on this interface are non-invasively aggregated into 5-tuple flows for ML detection.
                </p>
              </div>

              <div className="flex flex-col justify-end">
                {isRunning ? (
                  <button
                    onClick={handleStop}
                    disabled={actionLoading}
                    className="w-full py-2.5 px-4 bg-red-600 hover:bg-red-700 text-white rounded-lg font-semibold text-sm transition-all flex items-center justify-center space-x-2 shadow-glowRed disabled:opacity-50"
                  >
                    <Square className="w-4 h-4" />
                    <span>{actionLoading ? 'Stopping...' : 'Stop Packet Capture'}</span>
                  </button>
                ) : (
                  <button
                    onClick={handleStartLive}
                    disabled={actionLoading || !prereqs?.ready_for_live}
                    className="w-full py-2.5 px-4 bg-purple-600 hover:bg-purple-700 text-white rounded-lg font-semibold text-sm transition-all flex items-center justify-center space-x-2 shadow-glowBlue disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    <Radio className="w-4 h-4" />
                    <span>{actionLoading ? 'Starting...' : 'Start Hardware Sniffing'}</span>
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      <EndpointSnapshotPanel />
      <WindowsInterfaceTelemetryPanel />

      {/* Real-Time KPIs Grid */}
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
        {/* KPI 1 */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-4 shadow-card">
          <div className="flex items-center justify-between text-cyber-textMuted text-xs mb-1 font-medium">
            <span>Bandwidth</span>
            <Activity className="w-4 h-4 text-blue-400" />
          </div>
          <div className="text-xl font-bold font-mono text-cyber-textMain">
            {status?.bandwidth_kbps ? `${status.bandwidth_kbps.toFixed(1)} KB/s` : '0.0 KB/s'}
          </div>
          <div className="text-[10px] text-cyber-textMuted mt-1">Throughput rate</div>
        </div>

        {/* KPI 2 */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-4 shadow-card">
          <div className="flex items-center justify-between text-cyber-textMuted text-xs mb-1 font-medium">
            <span>Packets</span>
            <Zap className="w-4 h-4 text-amber-400" />
          </div>
          <div className="text-xl font-bold font-mono text-cyber-textMain">
            {status?.total_packets?.toLocaleString() || 0}
          </div>
          <div className="text-[10px] text-cyber-textMuted mt-1">Frames processed</div>
        </div>

        {/* KPI 3 */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-4 shadow-card">
          <div className="flex items-center justify-between text-cyber-textMuted text-xs mb-1 font-medium">
            <span>Active Flows</span>
            <Server className="w-4 h-4 text-indigo-400" />
          </div>
          <div className="text-xl font-bold font-mono text-cyber-textMain">
            {status?.active_flows || 0}
          </div>
          <div className="text-[10px] text-cyber-textMuted mt-1">5-tuple conversations</div>
        </div>

        {/* KPI 4 */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-4 shadow-card">
          <div className="flex items-center justify-between text-cyber-textMuted text-xs mb-1 font-medium">
            <span>Flows Processed</span>
            <Layers className="w-4 h-4 text-purple-400" />
          </div>
          <div className="text-xl font-bold font-mono text-cyber-textMain">
            {status?.total_flows?.toLocaleString() || 0}
          </div>
          <div className="text-[10px] text-cyber-textMuted mt-1">Completed flow records</div>
        </div>

        {/* KPI 5 */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-4 shadow-card">
          <div className="flex items-center justify-between text-cyber-textMuted text-xs mb-1 font-medium">
            <span>Anomalies</span>
            <AlertTriangle className="w-4 h-4 text-orange-400" />
          </div>
          <div className="text-xl font-bold font-mono text-orange-400">
            {status?.total_anomalies?.toLocaleString() || 0}
          </div>
          <div className="text-[10px] text-cyber-textMuted mt-1">Model-backed predictions</div>
        </div>

        {/* KPI 6 */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-4 shadow-card">
          <div className="flex items-center justify-between text-cyber-textMuted text-xs mb-1 font-medium">
            <span>Critical Alerts</span>
            <ShieldAlert className="w-4 h-4 text-red-400" />
          </div>
          <div className="text-xl font-bold font-mono text-red-400">
            {status?.total_alerts?.toLocaleString() || 0}
          </div>
          <div className="text-[10px] text-cyber-textMuted mt-1">Correlated to incidents</div>
        </div>
      </div>

      {/* Real-Time Bandwidth Chart */}
      <div className="bg-cyber-surface border border-cyber-border rounded-xl p-6 shadow-card space-y-4">
        <div className="flex items-center justify-between">
          <div className="flex items-center space-x-2">
            <Activity className="w-5 h-5 text-blue-400" />
            <h2 className="font-semibold text-cyber-textMain text-base">
              Live Network Bandwidth & Activity (KB/s)
            </h2>
          </div>
          <span className="text-xs text-cyber-textMuted font-mono">
            Elapsed: {status?.elapsed_seconds || 0}s | Window: 30s
          </span>
        </div>

        <div className="h-44 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <AreaChart data={bandwidthHistory.length > 0 ? bandwidthHistory : [{ time: '00:00', bandwidth: 0, packets: 0 }]}>
              <defs>
                <linearGradient id="bandwidthGradient" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#3b82f6" stopOpacity={0.4} />
                  <stop offset="95%" stopColor="#3b82f6" stopOpacity={0.0} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#1e293b" />
              <XAxis dataKey="time" stroke="#64748b" fontSize={10} tickLine={false} />
              <YAxis stroke="#64748b" fontSize={10} tickLine={false} unit=" KB/s" />
              <Tooltip
                contentStyle={{
                  backgroundColor: '#0f172a',
                  borderColor: '#334155',
                  borderRadius: '0.5rem',
                  fontSize: '12px',
                }}
              />
              <Area
                type="monotone"
                dataKey="bandwidth"
                stroke="#3b82f6"
                strokeWidth={2}
                fillOpacity={1}
                fill="url(#bandwidthGradient)"
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        </div>
      </div>

      {/* Live Threat Feed & Alerts Split View */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-6">
        {/* Left: Streaming Flows Table (2 cols) */}
        <div className="lg:col-span-2 bg-cyber-surface border border-cyber-border rounded-xl p-6 shadow-card space-y-4">
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div>
              <h2 className="font-semibold text-cyber-textMain text-base flex items-center space-x-2">
                <Radio className="w-4 h-4 text-blue-400" />
                <span>Live Flow Evaluation Stream</span>
              </h2>
              <p className="text-xs text-cyber-textMuted">
                Real-time 5-tuple conversations scored against Random Forest & Isolation Forest
              </p>
            </div>

            {/* Table Filters */}
            <div className="flex items-center space-x-2">
              <div className="relative">
                <Search className="w-3.5 h-3.5 absolute left-2.5 top-2.5 text-cyber-textMuted" />
                <input
                  type="text"
                  placeholder="Filter IP or port..."
                  value={flowSearch}
                  onChange={(e) => setFlowSearch(e.target.value)}
                  className="bg-cyber-bg border border-cyber-border rounded-lg pl-8 pr-3 py-1.5 text-xs text-cyber-textMain focus:outline-none focus:border-blue-500 w-36"
                />
              </div>

              <button
                onClick={() => setFlowFilter(flowFilter === 'ALL' ? 'ANOMALIES_ONLY' : 'ALL')}
                className={`px-2.5 py-1.5 rounded-lg text-xs font-medium border transition-all ${
                  flowFilter === 'ANOMALIES_ONLY'
                    ? 'bg-orange-950/80 border-orange-700/60 text-orange-300'
                    : 'bg-cyber-bg border-cyber-border text-cyber-textMuted hover:text-cyber-textMain'
                }`}
              >
                {flowFilter === 'ANOMALIES_ONLY' ? 'Anomalies Only' : 'All Flows'}
              </button>
            </div>
          </div>

          {/* Table Container */}
          <div className="overflow-x-auto max-h-96 border border-cyber-border rounded-lg">
            <table className="w-full text-left text-xs">
              <thead className="bg-cyber-bg/80 text-cyber-textMuted uppercase font-semibold text-[10px] sticky top-0 z-10 border-b border-cyber-border">
                <tr>
                  <th className="py-2.5 px-3">Time</th>
                  <th className="py-2.5 px-3">Origin</th>
                  <th className="py-2.5 px-3">Source</th>
                  <th className="py-2.5 px-3">Destination</th>
                  <th className="py-2.5 px-3">Proto</th>
                  <th className="py-2.5 px-3">ML Prediction</th>
                  <th className="py-2.5 px-3">Score</th>
                  <th className="py-2.5 px-3">Risk</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-cyber-border font-mono">
                {displayedFlows.length === 0 ? (
                  <tr>
                    <td colSpan={8} className="text-center py-10 text-cyber-textMuted font-sans">
                      {isRunning
                        ? 'Waiting for first completed flow from the aggregator...'
                        : 'Monitoring engine is idle. Start simulation or live capture above.'}
                    </td>
                  </tr>
                ) : (
                  displayedFlows.map((flow, idx) => (
                    <tr
                      key={`${flow.timestamp}-${flow.src_ip}-${flow.dst_port}-${idx}`}
                      className={`hover:bg-slate-800/40 transition-colors ${
                        flow.risk_level === 'CRITICAL'
                          ? 'bg-red-950/15'
                          : flow.risk_level === 'HIGH'
                          ? 'bg-orange-950/10'
                          : ''
                      }`}
                    >
                      <td className="py-2 px-3 text-[11px] text-cyber-textMuted whitespace-nowrap">
                        {flow.timestamp.split(' ')[1] || flow.timestamp}
                      </td>
                      <td className="py-2 px-3 text-cyber-textMuted whitespace-nowrap">
                        {sourceLabel(flow.source_type)}
                        {flow.interface ? ` · ${flow.interface}` : ''}
                      </td>
                      <td className="py-2 px-3 text-cyber-textMain whitespace-nowrap">
                        {flow.src_ip}:{flow.src_port}
                      </td>
                      <td className="py-2 px-3 text-cyber-textMain whitespace-nowrap">
                        {flow.dst_ip}:{flow.dst_port}
                      </td>
                      <td className="py-2 px-3 text-cyber-textMuted">{flow.protocol}</td>
                      <td className="py-2 px-3">
                        <span
                          className={`px-2 py-0.5 rounded text-[10px] font-semibold ${
                            flow.predicted_label === 'BENIGN'
                              ? 'bg-emerald-950/80 text-emerald-400 border border-emerald-800/50'
                              : flow.predicted_label === 'PortScan'
                              ? 'bg-purple-950/80 text-purple-300 border border-purple-800/50'
                              : flow.predicted_label
                              ? 'bg-red-950/80 text-red-300 border border-red-800/50'
                              : 'bg-slate-900 text-slate-300 border border-slate-700'
                          }`}
                        >
                          {flow.predicted_label ??
                            (flow.prediction_status === 'inference_error'
                              ? 'Inference error'
                              : 'Model unavailable')}
                        </span>
                      </td>
                      <td className="py-2 px-3">
                        <div className="flex items-center space-x-1.5">
                          <span className="font-semibold text-[11px]">
                            {flow.anomaly_score === null
                              ? 'Unavailable'
                              : `${(flow.anomaly_score * 100).toFixed(0)}%`}
                          </span>
                        </div>
                      </td>
                      <td className="py-2 px-3">
                        {flow.risk_level === 'UNKNOWN' ? (
                          <span className="text-cyber-textMuted">Unknown</span>
                        ) : (
                          <Badge label={flow.risk_level} variant="risk" />
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* Right: Real-Time Correlated Alerts Feed (1 col) */}
        <div className="bg-cyber-surface border border-cyber-border rounded-xl p-6 shadow-card space-y-4">
          <div className="flex items-center justify-between border-b border-cyber-border pb-3">
            <div>
              <h2 className="font-semibold text-cyber-textMain text-base flex items-center space-x-2">
                <ShieldAlert className="w-4 h-4 text-red-400" />
                <span>Correlated Threat Alerts</span>
              </h2>
              <p className="text-xs text-cyber-textMuted">Persisted to SQLite database (deduplicated)</p>
            </div>
            <span className="text-xs font-mono font-bold px-2 py-0.5 rounded bg-red-950/80 text-red-400 border border-red-800/50">
              {recentAlerts.length}
            </span>
          </div>

          <div className="space-y-3 max-h-96 overflow-y-auto pr-1">
            {recentAlerts.length === 0 ? (
              <div className="text-center py-12 text-cyber-textMuted text-xs">
                No high-risk threat alerts triggered yet. Benign traffic is filtered automatically to prevent
                database bloat.
              </div>
            ) : (
              recentAlerts.map((alert) => (
                <div
                  key={alert.id}
                  className="p-3.5 rounded-lg bg-cyber-bg border border-cyber-border hover:border-red-600/50 transition-all space-y-2 text-xs"
                >
                  <div className="flex items-center justify-between">
                    <Badge label={alert.risk_level} variant="risk" />
                    <span className="text-[10px] text-cyber-textMuted font-mono">
                      {alert.timestamp.split(' ')[1] || alert.timestamp}
                    </span>
                  </div>

                  <div>
                    <div className="font-bold text-cyber-textMain text-sm">{alert.label}</div>
                    <div className="text-[11px] font-mono text-cyber-textMuted mt-0.5">
                      {alert.src_ip}:{alert.src_port} &rarr; {alert.dst_ip}:{alert.dst_port}
                    </div>
                  </div>

                  {alert.explanations && alert.explanations.length > 0 && (
                    <div className="bg-slate-900/80 p-2 rounded border border-slate-800 text-[11px] text-cyber-textMuted">
                      <span className="font-semibold text-slate-300">Top Factor: </span>
                      {alert.explanations[0].feature} ({alert.explanations[0].z_score} &sigma; dev)
                    </div>
                  )}

                  {onInvestigateAlert && (
                    <button
                      onClick={() =>
                        onInvestigateAlert({
                          id: alert.id,
                          analysis_id: status?.session_job_id || '',
                          dataset_id: 'live-monitoring-stream',
                          row_index: 0,
                          timestamp_str: alert.timestamp,
                          source_ip: alert.src_ip,
                          destination_ip: alert.dst_ip,
                          source_port: alert.src_port,
                          destination_port: alert.dst_port,
                          protocol: alert.protocol,
                          predicted_label: alert.label,
                          anomaly_score: alert.anomaly_score,
                          is_anomaly: 1,
                          risk_level: alert.risk_level,
                          status: 'NEW',
                          analyst_notes: null,
                          features_payload: null,
                          top_explanations: alert.explanations || null,
                          created_at: alert.timestamp,
                        })
                      }
                      className="w-full mt-1 py-1.5 px-2.5 rounded bg-blue-600/20 hover:bg-blue-600/30 text-blue-300 border border-blue-500/40 text-xs font-medium flex items-center justify-center space-x-1 transition-all"
                    >
                      <Bot className="w-3.5 h-3.5" />
                      <span>Investigate with AI Copilot</span>
                      <ArrowRight className="w-3 h-3 ml-1" />
                    </button>
                  )}
                </div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
