import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Background,
  Controls,
  MiniMap,
  ReactFlow,
  useEdgesState,
  useNodesState,
} from '@xyflow/react';
import type { Edge, Node } from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { AlertTriangle, Filter, RefreshCw, Server } from 'lucide-react';
import { api } from '../services/api';
import type { TopologyData, TopologyEdge, TopologyNode, TopologyNodeData } from '../types';

interface TopologyDataset {
  id: string;
  original_filename: string;
  available: boolean;
  has_ips: boolean;
}

class InvalidTopologyResponse extends Error {}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isTopologyDatasetList(value: unknown): value is TopologyDataset[] {
  if (!Array.isArray(value)) return false;
  const ids = new Set<string>();
  for (const item of value) {
    if (
      !isRecord(item)
      || typeof item.id !== 'string'
      || item.id.length === 0
      || ids.has(item.id)
      || typeof item.original_filename !== 'string'
      || item.original_filename.length === 0
      || typeof item.available !== 'boolean'
      || typeof item.has_ips !== 'boolean'
    ) {
      return false;
    }
    ids.add(item.id);
  }
  return true;
}

function parseTopologyResponse(value: unknown): TopologyData {
  if (
    !isRecord(value)
    || typeof value.available !== 'boolean'
    || (value.reason !== null && typeof value.reason !== 'string')
    || !Array.isArray(value.nodes)
    || !Array.isArray(value.edges)
  ) {
    throw new InvalidTopologyResponse();
  }

  const nodes: TopologyNode[] = [];
  const nodeIds = new Set<string>();
  for (const candidate of value.nodes) {
    if (
      !isRecord(candidate)
      || typeof candidate.id !== 'string'
      || candidate.id.length === 0
      || nodeIds.has(candidate.id)
      || (candidate.type !== undefined && candidate.type !== 'default')
      || !isRecord(candidate.position)
      || typeof candidate.position.x !== 'number'
      || !Number.isFinite(candidate.position.x)
      || typeof candidate.position.y !== 'number'
      || !Number.isFinite(candidate.position.y)
      || !isRecord(candidate.data)
      || typeof candidate.data.label !== 'string'
      || candidate.data.label.length === 0
      || typeof candidate.data.ip !== 'string'
      || candidate.data.ip.length === 0
      || typeof candidate.data.flow_count !== 'number'
      || !Number.isFinite(candidate.data.flow_count)
      || candidate.data.flow_count < 0
      || typeof candidate.data.is_risk !== 'boolean'
      || typeof candidate.data.threat_level !== 'string'
    ) {
      throw new InvalidTopologyResponse();
    }

    nodeIds.add(candidate.id);
    nodes.push({
      id: candidate.id,
      type: typeof candidate.type === 'string' ? candidate.type : undefined,
      position: { x: candidate.position.x, y: candidate.position.y },
      data: {
        label: candidate.data.label,
        ip: candidate.data.ip,
        flow_count: candidate.data.flow_count,
        is_risk: candidate.data.is_risk,
        threat_level: candidate.data.threat_level,
      },
    });
  }

  const edges: TopologyEdge[] = [];
  const edgeIds = new Set<string>();
  for (const candidate of value.edges) {
    if (
      !isRecord(candidate)
      || typeof candidate.id !== 'string'
      || candidate.id.length === 0
      || edgeIds.has(candidate.id)
      || typeof candidate.source !== 'string'
      || typeof candidate.target !== 'string'
      || !nodeIds.has(candidate.source)
      || !nodeIds.has(candidate.target)
      || (candidate.animated !== undefined && typeof candidate.animated !== 'boolean')
      || (candidate.label !== undefined && typeof candidate.label !== 'string')
    ) {
      throw new InvalidTopologyResponse();
    }

    let style: TopologyEdge['style'];
    if (candidate.style !== undefined) {
      if (
        !isRecord(candidate.style)
        || (candidate.style.stroke !== undefined && typeof candidate.style.stroke !== 'string')
        || (
          candidate.style.strokeWidth !== undefined
          && (typeof candidate.style.strokeWidth !== 'number' || !Number.isFinite(candidate.style.strokeWidth))
        )
      ) {
        throw new InvalidTopologyResponse();
      }
      style = {
        stroke: typeof candidate.style.stroke === 'string' ? candidate.style.stroke : undefined,
        strokeWidth: typeof candidate.style.strokeWidth === 'number'
          ? candidate.style.strokeWidth
          : undefined,
      };
    }

    edgeIds.add(candidate.id);
    edges.push({
      id: candidate.id,
      source: candidate.source,
      target: candidate.target,
      animated: typeof candidate.animated === 'boolean' ? candidate.animated : undefined,
      label: typeof candidate.label === 'string' ? candidate.label : undefined,
      style,
    });
  }

  if (!value.available && (nodes.length > 0 || edges.length > 0)) {
    throw new InvalidTopologyResponse();
  }

  if (
    (value.total_nodes !== undefined
      && (typeof value.total_nodes !== 'number' || !Number.isFinite(value.total_nodes) || value.total_nodes < 0))
    || (value.total_edges !== undefined
      && (typeof value.total_edges !== 'number' || !Number.isFinite(value.total_edges) || value.total_edges < 0))
  ) {
    throw new InvalidTopologyResponse();
  }

  return {
    available: value.available,
    reason: value.reason,
    total_nodes: typeof value.total_nodes === 'number' ? value.total_nodes : undefined,
    total_edges: typeof value.total_edges === 'number' ? value.total_edges : undefined,
    nodes,
    edges,
  };
}

function nodeStyle(node: TopologyNode) {
  return {
    background: node.data.is_risk ? '#450a0a' : '#0f172a',
    color: node.data.is_risk ? '#fca5a5' : '#e2e8f0',
    border: node.data.is_risk ? '2px solid #ef4444' : '1px solid #3b82f6',
    borderRadius: '10px',
    padding: '10px 14px',
    fontSize: '11px',
    fontFamily: 'monospace',
    boxShadow: node.data.is_risk ? '0 0 15px rgba(239, 68, 68, 0.4)' : 'none',
  };
}

function buildDisplayedGraph(
  topologyData: TopologyData | null,
  filterSuspiciousOnly: boolean,
): { nodes: Node<TopologyNodeData>[]; edges: Edge[] } {
  if (!topologyData?.available) return { nodes: [], edges: [] };

  const displayedEdges = filterSuspiciousOnly
    ? topologyData.edges.filter((edge) => edge.animated)
    : topologyData.edges;
  const connectedNodeIds = new Set<string>();
  displayedEdges.forEach((edge) => {
    connectedNodeIds.add(edge.source);
    connectedNodeIds.add(edge.target);
  });
  const displayedNodes = topologyData.nodes
    .filter((node) => !filterSuspiciousOnly || connectedNodeIds.has(node.id) || node.data.is_risk)
    .map((node) => ({
      id: node.id,
      type: node.type || 'default',
      position: node.position,
      data: node.data,
      style: nodeStyle(node),
    }));

  return { nodes: displayedNodes, edges: displayedEdges };
}

interface TopologyFlowCanvasProps {
  initialNodes: Node<TopologyNodeData>[];
  initialEdges: Edge[];
  onNodeSelect: (data: TopologyNodeData) => void;
}

const TopologyFlowCanvas: React.FC<TopologyFlowCanvasProps> = ({
  initialNodes,
  initialEdges,
  onNodeSelect,
}) => {
  const [nodes, , onNodesChange] = useNodesState<Node<TopologyNodeData>>(initialNodes);
  const [edges, , onEdgesChange] = useEdgesState<Edge>(initialEdges);

  return (
    <ReactFlow
      className="h-full w-full"
      nodes={nodes}
      edges={edges}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onNodeClick={(_event, node) => onNodeSelect(node.data)}
      fitView
      fitViewOptions={{ padding: 0.2 }}
      minZoom={0.2}
      maxZoom={2}
    >
      <Background color="#1e293b" gap={16} />
      <Controls className="border border-cyber-border bg-cyber-surface text-white" />
      <MiniMap
        nodeColor={(node) => (node.data.is_risk ? '#ef4444' : '#38bdf8')}
        className="rounded-lg border border-cyber-border bg-cyber-surface"
      />
    </ReactFlow>
  );
};

export const NetworkTopology: React.FC = () => {
  const [datasets, setDatasets] = useState<TopologyDataset[]>([]);
  const [selectedDatasetId, setSelectedDatasetId] = useState('');
  const [topologyData, setTopologyData] = useState<TopologyData | null>(null);
  const [topologyRevision, setTopologyRevision] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [selectedNodeData, setSelectedNodeData] = useState<TopologyNodeData | null>(null);
  const [filterSuspiciousOnly, setFilterSuspiciousOnly] = useState(false);
  const requestSequence = useRef(0);

  const fetchTopology = useCallback(async (datasetId: string, sequence: number) => {
    try {
      const response = await api.getTopology(datasetId);
      if (sequence !== requestSequence.current) return;
      setTopologyData(parseTopologyResponse(response));
      setTopologyRevision((revision) => revision + 1);
    } catch (error: unknown) {
      if (sequence !== requestSequence.current) return;
      setTopologyData(null);
      setLoadError(
        error instanceof InvalidTopologyResponse
          ? 'The topology response was incomplete or invalid. Retry the request.'
          : 'Could not load network topology. Check the connection and retry.',
      );
    } finally {
      if (sequence === requestSequence.current) setLoading(false);
    }
  }, []);

  const loadTopology = useCallback((datasetId: string) => {
    const sequence = ++requestSequence.current;
    setSelectedDatasetId(datasetId);
    setSelectedNodeData(null);
    setTopologyData(null);
    setLoadError(null);
    setLoading(true);
    void fetchTopology(datasetId, sequence);
  }, [fetchTopology]);

  const loadDatasets = useCallback(async (preferredDatasetId = '') => {
    const sequence = ++requestSequence.current;
    try {
      const response: unknown = await api.getDatasets();
      if (sequence !== requestSequence.current) return;
      if (!isTopologyDatasetList(response)) {
        setDatasets([]);
        setSelectedDatasetId('');
        setLoadError('Dataset availability information is missing. Refresh the API and retry.');
        return;
      }

      setDatasets(response);
      const availableDatasets = response.filter((dataset) => dataset.available);
      if (availableDatasets.length === 0) {
        setSelectedDatasetId('');
        setTopologyData({
          available: false,
          reason: response.length === 0
            ? 'No datasets are registered. Select a dataset containing source and destination IP addresses.'
            : 'No registered dataset has an available source file.',
          nodes: [],
          edges: [],
        });
        return;
      }

      const selectedDataset = availableDatasets.find((dataset) => dataset.id === preferredDatasetId)
        || availableDatasets.find((dataset) => dataset.has_ips)
        || availableDatasets[0];
      setSelectedDatasetId(selectedDataset.id);
      setSelectedNodeData(null);
      await fetchTopology(selectedDataset.id, sequence);
    } catch {
      if (sequence !== requestSequence.current) return;
      setLoadError('Unable to load datasets. Check the connection and retry.');
    } finally {
      if (sequence === requestSequence.current) setLoading(false);
    }
  }, [fetchTopology]);

  const retryLoad = useCallback(() => {
    setTopologyData(null);
    setLoadError(null);
    setLoading(true);
    setSelectedNodeData(null);
    void loadDatasets(selectedDatasetId);
  }, [loadDatasets, selectedDatasetId]);

  useEffect(() => {
    let active = true;
    void Promise.resolve().then(() => {
      if (active) return loadDatasets();
      return undefined;
    });
    return () => {
      active = false;
      requestSequence.current += 1;
    };
  }, [loadDatasets]);

  const displayedGraph = useMemo(
    () => buildDisplayedGraph(topologyData, filterSuspiciousOnly),
    [topologyData, filterSuspiciousOnly],
  );

  return (
    <div className="w-full min-w-0 space-y-6">
      <div className="flex min-w-0 flex-col items-start justify-between gap-4 xl:flex-row xl:items-center">
        <div className="min-w-0">
          <h2 className="text-xl font-bold text-white tracking-tight">Interactive Network Topology</h2>
          <p className="mt-0.5 text-xs text-cyber-textSecondary">
            Graph visualization of observed host endpoints and communication edges mapped from traffic records.
          </p>
        </div>

        <div className="flex w-full min-w-0 flex-col gap-3 text-xs sm:flex-row xl:w-auto">
          {datasets.length > 0 && (
            <select
              aria-label="Topology dataset"
              value={selectedDatasetId}
              onChange={(event) => {
                const dataset = datasets.find((item) => item.id === event.target.value);
                if (dataset?.available) loadTopology(dataset.id);
              }}
              className="w-full min-w-0 rounded-lg border border-cyber-border bg-cyber-surface p-2 text-white sm:flex-1 xl:w-auto"
            >
              {datasets.map((dataset) => (
                <option key={dataset.id} value={dataset.id} disabled={!dataset.available}>
                  {dataset.original_filename}{' '}
                  {!dataset.available ? '(Unavailable)' : dataset.has_ips ? '(IPs Mapped)' : '(No IPs)'}
                </option>
              ))}
            </select>
          )}

          <label className="flex shrink-0 items-center justify-between gap-2 rounded-lg border border-cyber-border bg-cyber-card px-3 py-2 text-cyber-textSecondary hover:text-white">
            <Filter className="h-3.5 w-3.5" />
            <span>High-Risk Connections Only</span>
            <input
              type="checkbox"
              checked={filterSuspiciousOnly}
              onChange={(event) => setFilterSuspiciousOnly(event.target.checked)}
              className="rounded accent-red-500"
            />
          </label>
          <button
            type="button"
            aria-label="Refresh topology"
            onClick={retryLoad}
            disabled={loading}
            className="inline-flex shrink-0 items-center justify-center gap-2 rounded-lg border border-cyber-border bg-cyber-card px-3 py-2 text-cyber-textSecondary hover:text-white disabled:opacity-60"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      {loadError && (
        <div role="alert" className="flex flex-col gap-3 rounded-lg border border-red-800 bg-red-950/30 p-4 text-sm text-red-200 sm:flex-row sm:items-center sm:justify-between">
          <span>{loadError}</span>
          <button
            type="button"
            onClick={retryLoad}
            disabled={loading}
            className="inline-flex items-center justify-center gap-2 rounded border border-red-700 px-3 py-2 text-xs font-semibold hover:bg-red-900/40 disabled:opacity-60"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Retry
          </button>
        </div>
      )}

      <div className="grid min-w-0 grid-cols-1 gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(16rem,1fr)]">
        <section
          data-testid="topology-canvas"
          aria-label="Network topology graph"
          className="relative h-[min(70vh,600px)] min-h-[360px] w-full min-w-0 overflow-hidden rounded-xl border border-cyber-border bg-cyber-bg"
        >
          {loading ? (
            <div role="status" className="absolute inset-0 flex items-center justify-center p-4 text-center text-xs text-cyber-textSecondary">
              Loading network topology...
            </div>
          ) : loadError ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center text-xs text-cyber-textMuted">
              <AlertTriangle className="h-8 w-8 text-red-400" />
              <span>Topology data could not be displayed.</span>
            </div>
          ) : topologyData?.available && displayedGraph.nodes.length === 0 ? (
            <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
              <Server className="h-8 w-8 text-cyber-textMuted" />
              <h3 className="text-sm font-semibold text-white">
                {filterSuspiciousOnly ? 'No high-risk connections found' : 'No observed endpoints found'}
              </h3>
              <p className="max-w-md text-xs text-cyber-textSecondary">
                {filterSuspiciousOnly
                  ? 'This dataset has no connections currently marked as high risk.'
                  : 'The selected dataset contains no usable source and destination IP pairs.'}
              </p>
            </div>
          ) : topologyData?.available ? (
            <TopologyFlowCanvas
              key={`${selectedDatasetId}-${topologyRevision}-${filterSuspiciousOnly}`}
              initialNodes={displayedGraph.nodes}
              initialEdges={displayedGraph.edges}
              onNodeSelect={setSelectedNodeData}
            />
          ) : (
            <div className="flex h-full flex-col items-center justify-center gap-4 p-6 text-center">
              <div className="flex h-14 w-14 items-center justify-center rounded-full border border-amber-600/40 bg-amber-950/40 text-amber-400">
                <AlertTriangle className="h-7 w-7" />
              </div>
              <div className="max-w-md">
                <h3 className="text-base font-bold text-white">Topology unavailable</h3>
                <p className="mt-2 text-xs leading-relaxed text-cyber-textSecondary">
                  {topologyData?.reason || 'The selected dataset does not contain recognizable source and destination IP addresses.'}
                </p>
                {datasets.some((dataset) => !dataset.available) && (
                  <p className="mt-3 text-xs text-amber-300">
                    Unavailable dataset records remain preserved; only datasets with available files can be analyzed here.
                  </p>
                )}
              </div>
            </div>
          )}
        </section>

        <aside className="min-w-0 rounded-xl border border-cyber-border bg-cyber-card p-5">
          <div className="mb-4 border-b border-cyber-border pb-3">
            <h3 className="flex items-center gap-2 text-sm font-bold text-white">
              <Server className="h-4 w-4 text-cyber-accentBlue" />
              <span>Node Telemetry Inspector</span>
            </h3>
            <p className="mt-1 text-[11px] text-cyber-textSecondary">
              Click any node on the graph to inspect flow attributes.
            </p>
          </div>

          {selectedNodeData ? (
            <div className="space-y-4 text-xs">
              <div className="space-y-2 rounded-lg border border-cyber-border bg-cyber-surface p-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[10px] font-semibold uppercase text-cyber-textMuted">IP Address</span>
                  <span className={`rounded border px-2 py-0.5 text-[10px] font-bold ${
                    selectedNodeData.is_risk
                      ? 'border-red-700 bg-red-950 text-red-300'
                      : 'border-blue-700 bg-blue-950 text-blue-300'
                  }`}>
                    {selectedNodeData.threat_level}
                  </span>
                </div>
                <p className="break-all font-mono text-base font-bold text-white">{selectedNodeData.ip}</p>
              </div>

              <div className="space-y-2">
                <div className="flex justify-between rounded border border-cyber-border bg-cyber-bg p-2.5 font-mono">
                  <span className="font-sans text-cyber-textSecondary">Observed Flows:</span>
                  <span className="font-bold text-white">{selectedNodeData.flow_count}</span>
                </div>
                <div className="flex justify-between rounded border border-cyber-border bg-cyber-bg p-2.5">
                  <span className="text-cyber-textSecondary">Risk Classification:</span>
                  <span className={selectedNodeData.is_risk ? 'font-bold text-red-400' : 'font-bold text-emerald-400'}>
                    {selectedNodeData.is_risk ? 'ANOMALOUS (High Priority)' : 'BENIGN BASELINE'}
                  </span>
                </div>
              </div>

              <p className="rounded-lg border border-cyber-border bg-cyber-surface p-3 text-[11px] leading-relaxed text-cyber-textSecondary">
                {selectedNodeData.is_risk
                  ? 'This endpoint was marked as high risk in the existing analysis data.'
                  : 'This endpoint is displayed from observed communication in the selected dataset.'}
              </p>
            </div>
          ) : (
            <div className="py-12 text-center text-xs text-cyber-textMuted">
              Select a host node on the graph to inspect its connection properties.
            </div>
          )}
        </aside>
      </div>
    </div>
  );
};
