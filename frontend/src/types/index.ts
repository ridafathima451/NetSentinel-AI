export type AnalysisMode = 'supervised' | 'unsupervised' | 'hybrid';
export type ModelAlgorithm = 'random_forest' | 'decision_tree';

export interface ColumnMeta {
  name: string;
  dtype: string;
  missing_count: number;
  is_numeric: boolean;
  unique_count: number;
  sample_values: any[];
  suggested_role: string;
}

export interface Dataset {
  id: string;
  filename: string;
  original_filename: string;
  file_size_bytes: number;
  row_count: number;
  column_count: number;
  has_labels: boolean;
  has_ips: boolean;
  has_timestamps: boolean;
  created_at: string;
  columns_metadata?: ColumnMeta[];
  available: boolean;
  availability_reason: string | null;
}

export interface DatasetPreview {
  dataset: Dataset;
  preview_rows: Record<string, any>[];
  total_rows: number;
  total_columns: number;
  missing_summary: Record<string, number>;
  duplicate_rows_count: number;
}

export interface AnalysisJob {
  id: string;
  dataset_id: string;
  pipeline_type: string;
  status: string;
  total_records: number;
  anomalies_detected: number;
  high_risk_count: number;
  medium_risk_count: number;
  low_risk_count: number;
  execution_time_seconds: number;
  summary_metrics?: Record<string, any>;
  created_at: string;
  error_message?: string;
}

export interface ReportHistoryItem {
  id: string;
  dataset_id: string;
  dataset_name: string | null;
  pipeline_type: string;
  status: string;
  total_records: number;
  anomalies_detected: number;
  created_at: string;
  html_report_available: boolean;
  html_report_reason: string | null;
  csv_export_available: boolean;
  csv_export_reason: string | null;
}

export interface DashboardStats {
  total_records_analyzed: number;
  total_anomalies_detected: number;
  completed_records_analyzed: number;
  completed_anomalies_detected: number;
  running_analysis_jobs: number;
  high_risk_alerts: number;
  active_models_count: number;
  datasets_count: number;
  last_analysis_time: string | null;
  traffic_class_distribution: { name: string; count: number }[];
  risk_level_distribution: { level: string; count: number }[];
  anomaly_score_bins: { bin: string; count: number }[];
  timeline_trend: { timestamp: string; total_records: number; anomalies: number; high_risk: number }[];
}

export interface TrainedModel {
  id: string;
  name: string;
  algorithm: string;
  task_type: string;
  dataset_name: string | null;
  training_rows: number;
  test_rows: number;
  features_used: string[];
  target_column: string | null;
  classes: string[] | null;
  accuracy: number | null;
  precision_macro: number | null;
  recall_macro: number | null;
  f1_macro: number | null;
  roc_auc: number | null;
  confusion_matrix: number[][] | null;
  class_report: Record<string, any> | null;
  feature_importances: { feature: string; importance: number }[] | null;
  created_at: string;
  status: string;
}

export interface ExplanationItem {
  feature: string;
  value: number;
  baseline_mean: number;
  z_score: number;
  contribution_score: number;
  rationale: string;
  method: string;
}

export interface Alert {
  id: string;
  analysis_id: string;
  dataset_id: string;
  row_index: number;
  timestamp_str: string | null;
  source_ip: string | null;
  destination_ip: string | null;
  source_port: number | null;
  destination_port: number | null;
  protocol: string | null;
  predicted_label: string;
  anomaly_score: number;
  is_anomaly: number;
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  status: 'NEW' | 'INVESTIGATING' | 'RESOLVED' | 'FALSE_POSITIVE';
  analyst_notes: string | null;
  features_payload: Record<string, any> | null;
  top_explanations: ExplanationItem[] | null;
  created_at: string;
}

export interface AlertListResponse {
  alerts: Alert[];
  total: number;
  page: number;
  page_size: number;
  total_pages: number;
}

export interface InvestigationNote {
  id: string;
  investigation_id: string;
  author: string;
  content: string;
  note_type: string;
  created_at: string;
}

export interface Investigation {
  id: string;
  title: string;
  summary: string | null;
  status: 'OPEN' | 'INVESTIGATING' | 'RESOLVED' | 'FALSE_POSITIVE';
  priority: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  correlation_reason: string | null;
  target_entity: string | null;
  alert_count: number;
  created_at: string;
  updated_at: string;
  notes: InvestigationNote[];
  alerts: Alert[];
}

export interface AIAssistantResponse {
  summary: string;
  observed_facts: string[];
  model_predictions: string[];
  hypotheses: string[];
  suggested_steps: string[];
  provider_used: string;
  limitations_notice: string;
}

export interface TopologyData {
  available: boolean;
  reason: string | null;
  total_nodes?: number;
  total_edges?: number;
  nodes: TopologyNode[];
  edges: TopologyEdge[];
}

export interface TopologyNode {
  id: string;
  type?: string;
  position: { x: number; y: number };
  data: TopologyNodeData;
}

export interface TopologyNodeData extends Record<string, unknown> {
  label: string;
  ip: string;
  flow_count: number;
  is_risk: boolean;
  threat_level: string;
}

export interface TopologyEdge {
  id: string;
  source: string;
  target: string;
  animated?: boolean;
  label?: string;
  style?: { stroke?: string; strokeWidth?: number };
}

export interface SystemStatus {
  project_name: string;
  version: string;
  database: {
    type: string;
    connected: boolean;
  };
  inventory: {
    datasets_count: number;
    trained_models_count: number;
    analyses_executed: number;
    total_alerts: number;
  };
  integrations: {
    gemini_api_configured: boolean;
    gemini_model: string;
  };
  monitoring: {
    is_enabled: boolean;
    status: string;
    authorized_sources_supported?: string[];
  };
  limitations: string[];
}

export interface MonitoringPrerequisites {
  is_admin: boolean;
  has_pcap: boolean;
  ready_for_live: boolean;
  capture_enabled: boolean;
  payload_free_capture?: boolean;
  os: string;
  pcap_instructions: string;
}

export type MonitoringSource = 'local_packet_capture' | 'simulation' | 'offline';

export interface EndpointSnapshotRecord {
  source_type: 'endpoint_snapshot';
  protocol: 'TCP' | 'UDP';
  address_family: 4 | 6;
  process_id: number | null;
  local_address: string;
  local_port: number;
  remote_address: string | null;
  remote_port: number | null;
  tcp_state: number | null;
  local_scope_id: number | null;
  remote_scope_id: number | null;
}

export type EndpointSnapshotState = 'complete' | 'partial' | 'failed' | 'unsupported';
export type EndpointTableState = 'complete' | 'partial' | 'unavailable' | 'unsupported';

export interface EndpointSnapshotResponse {
  source_type: 'endpoint_snapshot';
  status: EndpointSnapshotState;
  supported: boolean;
  complete: boolean;
  collected_at: string | null;
  collection_duration_ms: number;
  tcp_endpoints: EndpointSnapshotRecord[];
  udp_endpoints: EndpointSnapshotRecord[];
  table_status: Record<string, EndpointTableState>;
  diagnostics: {
    reason: string | null;
    invalid_record_count: number;
    duplicate_record_count: number;
    dropped_record_count: number;
    table_errors: Record<string, string>;
  };
}

export interface WindowsTelemetryInterface {
  interface_id: string;
  label: string;
  operational_status: string;
  selectable: boolean;
}

export interface WindowsTelemetryInterfaceListResponse {
  source_type: 'windows_interface_counters';
  supported: boolean;
  complete: boolean;
  status: 'available' | 'partial' | 'unsupported' | 'unavailable';
  interfaces: WindowsTelemetryInterface[];
  error_code: string | null;
  message: string | null;
}

export type WindowsTelemetryMeasurementStatus =
  | 'baseline'
  | 'measured'
  | 'counter_reset_or_wrap'
  | 'interval_unavailable';

export interface WindowsTelemetryMeasurement {
  source_type: 'windows_interface_counters';
  measurement_type: 'per_interface_counter_delta';
  interface_id: string;
  interface_label: string;
  operational_status: string;
  observed_at: string;
  interval_seconds: number | null;
  measurement_status: WindowsTelemetryMeasurementStatus;
  incoming_bytes_per_second: number | null;
  outgoing_bytes_per_second: number | null;
  incoming_packets_per_second: number | null;
  outgoing_packets_per_second: number | null;
}

export interface WindowsTelemetrySession {
  source_type: 'windows_interface_counters';
  supported: boolean;
  session_state:
    | 'not_started'
    | 'starting'
    | 'running'
    | 'degraded'
    | 'stopping'
    | 'stopped'
    | 'unsupported'
    | 'unavailable';
  session_active: boolean;
  selected_interface_id: string | null;
  selected_interface_label: string | null;
  selected_interface_status: string | null;
  selected_interface_available: boolean | null;
  poll_interval_seconds: number;
  started_at: string | null;
  last_poll_at: string | null;
  last_successful_measurement_at: string | null;
  poll_count: number;
  poll_error_count: number;
  latest_measurement: WindowsTelemetryMeasurement | null;
  error_code: string | null;
  message: string | null;
}

export interface CaptureHealth {
  status: 'capturing' | 'starting' | 'error' | 'stopped' | 'simulation' | 'not_applicable' | 'offline';
  last_capture_at: string | null;
  packets_captured: number;
  bytes_captured: number;
  packets_dropped: number;
  packets_ignored: number;
  queue_size: number;
  queue_capacity: number;
  interface: string | null;
  reason: string | null;
}

export interface DetectorHealth {
  status: 'ready' | 'unavailable' | 'error';
  artifact_loaded: boolean;
  model_backed: boolean;
  reason: string | null;
}

export interface NetworkInterfaceItem {
  id: string;
  name: string;
  description: string;
  ip: string;
  mac: string;
  guid: string;
}

export interface MonitoringStatus {
  status: 'DISCONNECTED' | 'RUNNING' | 'ERROR';
  is_enabled: boolean;
  mode: 'idle' | 'simulated' | 'live';
  source_type?: MonitoringSource;
  scenario: string;
  interface: string;
  speed: number;
  active_flows: number;
  total_packets: number;
  total_flows: number;
  total_anomalies: number;
  total_alerts: number;
  total_bytes: number;
  bandwidth_kbps: number;
  elapsed_seconds: number;
  session_job_id: string | null;
  model_name: string;
  detector_health?: DetectorHealth;
  capture_health?: CaptureHealth;
  prerequisites?: MonitoringPrerequisites;
}

export interface LiveFlowEvent {
  timestamp: string;
  src_ip: string;
  dst_ip: string;
  src_port: number;
  dst_port: number;
  protocol: string;
  bytes: number;
  packets: number;
  duration_seconds: number;
  source_type?: MonitoringSource;
  interface?: string | null;
  prediction_status?: 'ready' | 'model_unavailable' | 'inference_error';
  anomaly_score: number | null;
  is_anomaly: boolean | null;
  risk_level: 'UNKNOWN' | 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  predicted_label: string | null;
}

export interface LiveAlertEvent {
  id: string;
  timestamp: string;
  src_ip: string;
  dst_ip: string;
  src_port: number;
  dst_port: number;
  protocol: string;
  label: string;
  anomaly_score: number;
  risk_level: 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
  source_type?: MonitoringSource;
  interface?: string | null;
  explanations?: ExplanationItem[];
}

export interface LiveTelemetryResponse extends MonitoringStatus {
  recent_flows: LiveFlowEvent[];
  recent_alerts: LiveAlertEvent[];
}
