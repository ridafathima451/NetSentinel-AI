import {
  Dataset,
  DatasetPreview,
  AnalysisJob,
  ReportHistoryItem,
  DashboardStats,
  TrainedModel,
  Alert,
  AlertListResponse,
  Investigation,
  InvestigationNote,
  AIAssistantResponse,
  TopologyData,
  SystemStatus,
  MonitoringStatus,
  NetworkInterfaceItem,
  MonitoringPrerequisites,
  LiveTelemetryResponse,
  EndpointSnapshotResponse,
  WindowsTelemetryInterfaceListResponse,
  WindowsTelemetrySession,
  AnalysisMode,
  ModelAlgorithm,
} from '../types';
import { getAccessToken } from '../auth';

const API_BASE = import.meta.env.VITE_API_BASE_URL || '/api';

export function getMonitoringWebSocketUrl(): string {
  const apiUrl = new URL(API_BASE, window.location.origin);
  const protocol = apiUrl.protocol === 'https:' ? 'wss:' : 'ws:';
  const apiPath = apiUrl.pathname.replace(/\/+$/, '');
  return `${protocol}//${apiUrl.host}${apiPath}/monitoring/ws`;
}

async function requestHeaders(initial?: HeadersInit, authenticated = true): Promise<Headers> {
  const headers = new Headers(initial);
  if (authenticated) {
    const token = await getAccessToken();
    if (!token) throw new Error('Sign in to access this application.');
    headers.set('Authorization', `Bearer ${token}`);
  }
  return headers;
}

async function readError(res: Response): Promise<string> {
  const body = await res.text();
  try {
    const parsed: { detail?: string } = JSON.parse(body);
    return parsed.detail || 'API request failed';
  } catch {
    return 'API request failed';
  }
}

async function request<T>(url: string, options?: RequestInit, authenticated = true): Promise<T> {
  const res = await fetch(`${API_BASE}${url}`, {
    ...options,
    headers: await requestHeaders(options?.headers, authenticated),
  });
  if (!res.ok) {
    throw new Error(await readError(res));
  }
  return res.json();
}

async function requestBlob(url: string): Promise<Blob> {
  const res = await fetch(`${API_BASE}${url}`, {
    headers: await requestHeaders(),
  });
  if (!res.ok) throw new Error(await readError(res));
  return res.blob();
}

function downloadBlob(blob: Blob, filename: string): void {
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = objectUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

export const api = {
  // System & Health
  getHealth: () => request<{ status: string; service: string; version: string; database_connected: boolean }>('/health', undefined, false),
  getSystemStatus: () => request<SystemStatus>('/system/status'),

  // Datasets
  getDatasets: () => request<Dataset[]>('/datasets'),
  previewDataset: (id: string) => request<DatasetPreview>(`/datasets/${id}/preview`),
  uploadDataset: async (file: File): Promise<Dataset> => {
    const formData = new FormData();
    formData.append('file', file);
    return request<Dataset>('/datasets/upload', {
      method: 'POST',
      body: formData,
    });
  },
  generateSampleDataset: () => request<Dataset>('/datasets/generate-sample', { method: 'POST' }),
  deleteDataset: (id: string) => request<{ message: string }>(`/datasets/${id}`, { method: 'DELETE' }),

  // Models
  getModels: () => request<TrainedModel[]>('/models'),
  getModel: (id: string) => request<TrainedModel>(`/models/${id}`),
  trainModel: (payload: {
    dataset_id: string;
    algorithm?: ModelAlgorithm;
    target_column?: string;
    feature_columns?: string[];
    test_size?: number;
    n_estimators?: number;
    max_depth?: number;
  }) => request<TrainedModel>('/models/train', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }),
  deleteModel: (id: string) => request<{ message: string }>(`/models/${id}`, { method: 'DELETE' }),

  // Analysis & Dashboard
  getDashboardStats: () => request<DashboardStats>('/analysis/dashboard'),
  runAnalysis: (payload: {
    dataset_id: string;
    model_id?: string;
    mode: AnalysisMode;
    contamination?: number;
    selected_features?: string[];
    label_column?: string;
  }) => request<AnalysisJob>('/analysis/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }),
  downloadExportCsv: async (jobId: string) => {
    const blob = await requestBlob(`/analysis/${jobId}/export-csv`);
    downloadBlob(blob, `analysis-results-${jobId}.csv`);
  },
  getReportHistory: () => request<ReportHistoryItem[]>('/reports/history'),
  getHtmlReport: (analysisId: string) =>
    requestBlob(`/reports/analysis/${analysisId}/html`),

  // Alerts
  getAlerts: (params: {
    risk_level?: string;
    status?: string;
    predicted_label?: string;
    dataset_id?: string;
    search?: string;
    page?: number;
    page_size?: number;
  }) => {
    const query = new URLSearchParams();
    if (params.risk_level) query.set('risk_level', params.risk_level);
    if (params.status) query.set('status', params.status);
    if (params.predicted_label) query.set('predicted_label', params.predicted_label);
    if (params.dataset_id) query.set('dataset_id', params.dataset_id);
    if (params.search) query.set('search', params.search);
    if (params.page) query.set('page', params.page.toString());
    if (params.page_size) query.set('page_size', params.page_size.toString());

    return request<AlertListResponse>(`/alerts?${query.toString()}`);
  },
  getAlert: (id: string) => request<Alert>(`/alerts/${id}`),
  updateAlertStatus: (id: string, payload: { status: string; analyst_notes?: string }) => request<Alert>(`/alerts/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }),

  // Investigations
  getInvestigations: (status?: string) => {
    const query = status ? `?status=${status}` : '';
    return request<Investigation[]>(`/investigations${query}`);
  },
  getInvestigation: (id: string) => request<Investigation>(`/investigations/${id}`),
  createInvestigation: (payload: { title: string; summary?: string; priority?: string; alert_ids?: string[] }) =>
    request<Investigation>('/investigations', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  autoCorrelateAlerts: () => request<{ message: string }>('/investigations/auto-correlate', { method: 'POST' }),
  updateInvestigation: (id: string, payload: { title?: string; summary?: string; status?: string; priority?: string }) =>
    request<Investigation>(`/investigations/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  addInvestigationNote: (id: string, payload: { content: string; author?: string }) =>
    request<InvestigationNote>(`/investigations/${id}/notes`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),

  // AI Assistant
  queryAssistant: (payload: {
    alert_id?: string;
    investigation_id?: string;
    dataset_id?: string;
    query?: string;
  }) => request<AIAssistantResponse>('/assistant/query', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }),

  // Reports

  // Topology
  getTopology: (datasetId: string) => request<TopologyData>(`/topology/${datasetId}`),

  // Real-Time Monitoring
  getMonitoringStatus: () => request<MonitoringStatus>('/monitoring/status'),
  getMonitoringInterfaces: () =>
    request<{ interfaces: NetworkInterfaceItem[]; prerequisites: MonitoringPrerequisites }>('/monitoring/interfaces'),
  startSimulation: (payload: { scenario: string; speed: number; model_id?: string }) =>
    request<{ message: string; status: MonitoringStatus }>('/monitoring/start-simulation', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  startLiveMonitoring: (payload: { interface: string; model_id?: string }) =>
    request<{ message: string; status: MonitoringStatus }>('/monitoring/start-live', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }),
  stopMonitoring: () => request<{ message: string; status: MonitoringStatus }>('/monitoring/stop', { method: 'POST' }),
  getMonitoringTelemetry: () => request<LiveTelemetryResponse>('/monitoring/telemetry'),
  requestEndpointSnapshot: () =>
    request<EndpointSnapshotResponse>('/monitoring/endpoint-snapshot', {
      method: 'POST',
    }),
  getWindowsTelemetryInterfaces: () =>
    request<WindowsTelemetryInterfaceListResponse>(
      '/monitoring/windows-interface-telemetry/interfaces',
    ),
  startWindowsTelemetry: (interface_id: string) =>
    request<WindowsTelemetrySession>(
      '/monitoring/windows-interface-telemetry/start',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ interface_id }),
      },
    ),
  getWindowsTelemetryLatest: () =>
    request<WindowsTelemetrySession>(
      '/monitoring/windows-interface-telemetry/latest',
    ),
  stopWindowsTelemetry: () =>
    request<WindowsTelemetrySession>(
      '/monitoring/windows-interface-telemetry/stop',
      { method: 'POST' },
    ),
};
