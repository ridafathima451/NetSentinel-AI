import React, { useState, useEffect, useCallback } from 'react';
import {
  UploadCloud,
  FileSpreadsheet,
  Play,
  Download,
  Trash2,
  Sparkles,
  Sliders,
  CheckCircle2,
  AlertTriangle,
} from 'lucide-react';
import { api } from '../services/api';
import { AnalysisMode, Dataset, DatasetPreview, AnalysisJob, TrainedModel } from '../types';

const getAvailabilityMessage = (dataset: Dataset): string => {
  if (dataset.id === 'live-monitoring-stream') {
    return 'Historical Live Network Stream placeholder. Its PCAP file is missing from configured storage.';
  }
  return dataset.availability_reason || 'Dataset file is unavailable from configured storage.';
};

export const TrafficAnalysis: React.FC = () => {
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [models, setModels] = useState<TrainedModel[]>([]);
  const [selectedDataset, setSelectedDataset] = useState<Dataset | null>(null);
  const [previewData, setPreviewData] = useState<DatasetPreview | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [analysisResult, setAnalysisResult] = useState<AnalysisJob | null>(null);
  const [analyzing, setAnalyzing] = useState(false);

  // Analysis run configuration state
  const [showRunModal, setShowRunModal] = useState(false);
  const [analysisMode, setAnalysisMode] = useState<AnalysisMode>('unsupervised');
  const [analysisError, setAnalysisError] = useState<string | null>(null);
  const [contamination, setContamination] = useState<number>(0.05);
  const [selectedModelId, setSelectedModelId] = useState<string>('');
  const [selectedFeatures, setSelectedFeatures] = useState<string[]>([]);
  const [labelColumn, setLabelColumn] = useState<string>('');

  const loadPreview = useCallback(async (dataset: Dataset) => {
    setPreviewData(null);
    setPreviewError(null);
    setSelectedFeatures([]);
    setLabelColumn('');
    if (!dataset.available) {
      setPreviewError(getAvailabilityMessage(dataset));
      return;
    }

    try {
      const prev = await api.previewDataset(dataset.id);
      setPreviewData(prev);
      setLabelColumn(
        prev.dataset.columns_metadata?.find((column) => column.suggested_role === 'target')?.name || '',
      );
      // Initialize selected features to candidate feature columns
      if (prev.dataset.columns_metadata) {
        const feats = prev.dataset.columns_metadata
          .filter((c) => c.suggested_role === 'feature')
          .map((c) => c.name);
        setSelectedFeatures(feats.length > 0 ? feats : prev.dataset.columns_metadata.map((c) => c.name));
      }
    } catch (err: unknown) {
      setPreviewError(err instanceof Error ? err.message : 'Dataset preview is unavailable.');
    }
  }, []);

  const fetchDatasets = useCallback(async () => {
    try {
      setLoading(true);
      setLoadError(null);
      const data = await api.getDatasets();
      setDatasets(data);
      const defaultDataset = data.find((dataset) => dataset.available) || data[0];
      if (defaultDataset && !selectedDataset) {
        setSelectedDataset(defaultDataset);
        await loadPreview(defaultDataset);
      }
      const modelList = await api.getModels();
      setModels(modelList);
    } catch (err: unknown) {
      console.error('Failed to fetch datasets:', err);
      setLoadError(err instanceof Error ? err.message : 'Dataset information is unavailable.');
    } finally {
      setLoading(false);
    }
  }, [loadPreview, selectedDataset]);

  useEffect(() => {
    let isMounted = true;
    Promise.all([
      api.getDatasets(),
      api.getModels(),
    ])
      .then(([data, modelList]) => {
        if (!isMounted) return;
        setDatasets(data);
        setModels(modelList);
        setLoadError(null);
        if (data.length > 0) {
          const defaultDataset = data.find((dataset) => dataset.available) || data[0];
          setSelectedDataset(defaultDataset);
          loadPreview(defaultDataset);
        }
      })
      .catch((err) => {
        console.error('Failed to fetch datasets:', err);
        if (isMounted) {
          setLoadError(err instanceof Error ? err.message : 'Dataset information is unavailable.');
        }
      })
      .finally(() => {
        if (isMounted) setLoading(false);
      });

    return () => {
      isMounted = false;
    };
  }, [loadPreview]);

  const handleFileUpload = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file) return;

    try {
      setUploading(true);
      const newDs = await api.uploadDataset(file);
      await fetchDatasets();
      setSelectedDataset(newDs);
      loadPreview(newDs);
    } catch (err: any) {
      alert(`Upload error: ${err.message}`);
    } finally {
      setUploading(false);
    }
  };

  const handleGenerateSample = async () => {
    try {
      setUploading(true);
      const sample = await api.generateSampleDataset();
      await fetchDatasets();
      setSelectedDataset(sample);
      loadPreview(sample);
    } catch (err: any) {
      alert(`Sample generation error: ${err.message}`);
    } finally {
      setUploading(false);
    }
  };

  const handleDeleteDataset = async (id: string) => {
    if (!confirm('Are you sure you want to delete this dataset?')) return;
    try {
      await api.deleteDataset(id);
      if (selectedDataset?.id === id) {
        setSelectedDataset(null);
        setPreviewData(null);
        setPreviewError(null);
      }
      fetchDatasets();
    } catch (err: any) {
      alert(`Delete error: ${err.message}`);
    }
  };

  const handleRunAnalysis = async () => {
    if (!selectedDataset?.available) return;
    try {
      setAnalyzing(true);
      setAnalysisError(null);
      const job = await api.runAnalysis({
        dataset_id: selectedDataset.id,
        model_id:
          analysisMode === 'supervised' || analysisMode === 'hybrid'
            ? selectedModelId || undefined
            : undefined,
        mode: analysisMode,
        contamination:
          analysisMode === 'supervised' ? undefined : contamination,
        selected_features:
          analysisMode === 'supervised' || selectedFeatures.length === 0
            ? undefined
            : selectedFeatures.filter((feature) => feature !== labelColumn),
        label_column:
          analysisMode === 'supervised' ? undefined : labelColumn || undefined,
      });
      setAnalysisResult(job);
      setShowRunModal(false);
    } catch (err: any) {
      setAnalysisError(err instanceof Error ? err.message : 'Analysis failed. Try again.');
    } finally {
      setAnalyzing(false);
    }
  };

  const labelColumnOptions =
    previewData?.dataset.columns_metadata || selectedDataset?.columns_metadata || [];

  return (
    <div className="space-y-6">
      {/* Top Header */}
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
        <div>
          <h2 className="text-xl font-bold text-white tracking-tight">Network Traffic Analysis</h2>
          <p className="text-xs text-cyber-textSecondary mt-0.5">
            Ingest, inspect, validate, and execute machine learning anomaly detection on network packet flows.
          </p>
        </div>
        <div className="flex items-center space-x-3">
          <label className="flex items-center space-x-2 px-3 py-1.5 bg-cyber-card border border-cyber-border hover:border-cyber-accent text-white rounded-lg text-xs font-semibold cursor-pointer transition">
            <UploadCloud className="w-4 h-4 text-cyber-accentBlue" />
            <span>{uploading ? 'Processing File...' : 'Upload CSV Dataset'}</span>
            <input
              type="file"
              accept=".csv"
              onChange={handleFileUpload}
              disabled={uploading}
              className="hidden"
            />
          </label>
          <button
            onClick={handleGenerateSample}
            disabled={uploading}
            className="flex items-center space-x-1.5 px-3 py-1.5 bg-gradient-to-r from-blue-600 to-indigo-600 text-white rounded-lg text-xs font-semibold hover:from-blue-500 hover:to-indigo-500 transition shadow-glow"
          >
            <Sparkles className="w-3.5 h-3.5" />
            <span>Generate Research Sample</span>
          </button>
        </div>
      </div>

      {loadError && (
        <div role="alert" className="flex items-center justify-between gap-3 rounded-lg border border-red-500/40 bg-red-950/20 p-3 text-xs text-red-200">
          <span>Dataset information could not be loaded: {loadError}</span>
          <button
            type="button"
            onClick={() => void fetchDatasets()}
            disabled={loading}
            className="shrink-0 text-cyber-accentBlue hover:underline disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}

      {/* Dataset Selector & Management */}
      <div className="grid grid-cols-1 lg:grid-cols-4 gap-6">
        <div className="cyber-card p-4 space-y-3">
          <h3 className="text-xs font-bold uppercase tracking-wider text-cyber-textSecondary flex items-center justify-between">
            <span>Registered Datasets</span>
            <span className="text-[10px] text-cyber-textMuted">{datasets.length} records</span>
          </h3>
          <div className="space-y-2 max-h-72 overflow-y-auto pr-1">
            {datasets.map((d) => {
              const isSelected = selectedDataset?.id === d.id;
              return (
                <div
                  key={d.id}
                  onClick={() => {
                    setSelectedDataset(d);
                    loadPreview(d);
                  }}
                  className={`p-3 rounded-lg border text-xs cursor-pointer transition flex items-center justify-between ${
                    isSelected
                      ? 'bg-cyber-accent/15 border-cyber-accent/50 text-white'
                      : 'bg-cyber-surface border-cyber-border hover:border-cyber-borderGlow text-cyber-textSecondary'
                  }`}
                >
                  <div className="truncate mr-2">
                    <p className="font-semibold truncate flex items-center gap-1">
                      <span className="truncate">{d.original_filename}</span>
                      <span className={d.available ? 'text-emerald-400' : 'text-red-300'}>
                        {d.available ? 'Available' : 'Unavailable'}
                      </span>
                    </p>
                    <p className="text-[10px] text-cyber-textMuted mt-0.5">
                      {d.available
                        ? `${d.row_count.toLocaleString()} rows • ${(d.file_size_bytes / 1024).toFixed(0)} KB`
                        : getAvailabilityMessage(d)}
                    </p>
                  </div>
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      handleDeleteDataset(d.id);
                    }}
                    disabled={!d.available}
                    className="text-cyber-textMuted hover:text-red-400 p-1 disabled:cursor-not-allowed disabled:opacity-40"
                    title={d.available ? 'Delete dataset' : 'Unavailable dataset history is preserved'}
                  >
                    <Trash2 className="w-3.5 h-3.5" />
                  </button>
                </div>
              );
            })}
            {datasets.length === 0 && !loading && (
              <p className="text-xs text-cyber-textMuted py-4 text-center">
                No datasets yet. Upload a CSV or generate a sample above.
              </p>
            )}
          </div>
        </div>

        {/* Selected Dataset Details & Analysis Action Bar */}
        <div className="lg:col-span-3 cyber-card p-5 space-y-4">
          {selectedDataset ? (
            <>
              <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center pb-4 border-b border-cyber-border gap-4">
                <div>
                  <h3 className="text-base font-bold text-white flex items-center space-x-2">
                    <FileSpreadsheet className="w-4 h-4 text-cyber-accentBlue" />
                    <span>{selectedDataset.original_filename}</span>
                  </h3>
                  {selectedDataset.available ? (
                    <div className="flex items-center space-x-3 text-xs text-cyber-textSecondary mt-1">
                    <span>Rows: <strong className="text-white font-mono">{selectedDataset.row_count.toLocaleString()}</strong></span>
                    <span>•</span>
                    <span>Columns: <strong className="text-white font-mono">{selectedDataset.column_count}</strong></span>
                    <span>•</span>
                    <span>Labels: <strong className={selectedDataset.has_labels ? 'text-emerald-400' : 'text-amber-400'}>{selectedDataset.has_labels ? 'Detected' : 'Unlabeled'}</strong></span>
                    <span>•</span>
                    <span>IP Endpoints: <strong className={selectedDataset.has_ips ? 'text-emerald-400' : 'text-slate-400'}>{selectedDataset.has_ips ? 'Mapped' : 'Not Present'}</strong></span>
                    </div>
                  ) : (
                    <p className="text-xs text-red-300 mt-1">Unavailable — historical metadata is retained; source file cannot be used.</p>
                  )}
                </div>

                <div className="flex items-center space-x-2">
                  <button
                    onClick={() => setShowRunModal(true)}
                    disabled={!selectedDataset.available}
                    className="flex items-center space-x-2 px-4 py-2 bg-gradient-to-r from-indigo-600 to-blue-600 hover:from-indigo-500 hover:to-blue-500 text-white rounded-lg text-xs font-semibold transition shadow-glow disabled:cursor-not-allowed disabled:opacity-40"
                  >
                    <Play className="w-3.5 h-3.5" />
                    <span>Run ML Pipeline</span>
                  </button>
                </div>
              </div>

              {previewError && (
                <div role="alert" className="flex items-start gap-2 rounded-lg border border-amber-500/40 bg-amber-950/20 p-3 text-xs text-amber-200">
                  <AlertTriangle className="w-4 h-4 shrink-0" />
                  <span>{previewError}</span>
                </div>
              )}

              {/* Data Quality & Schema Inspection */}
              {previewData && (
                <div className="space-y-4">
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs">
                    <div className="p-3 bg-cyber-surface rounded-lg border border-cyber-border">
                      <span className="text-cyber-textMuted block text-[10px] uppercase">Missing Values</span>
                      <span className="font-mono text-sm font-bold text-white">
                        {Object.values(previewData.missing_summary).reduce((a, b) => a + b, 0)}
                      </span>
                    </div>
                    <div className="p-3 bg-cyber-surface rounded-lg border border-cyber-border">
                      <span className="text-cyber-textMuted block text-[10px] uppercase">Duplicate Rows</span>
                      <span className="font-mono text-sm font-bold text-white">
                        {previewData.duplicate_rows_count}
                      </span>
                    </div>
                    <div className="p-3 bg-cyber-surface rounded-lg border border-cyber-border">
                      <span className="text-cyber-textMuted block text-[10px] uppercase">Feature Columns</span>
                      <span className="font-mono text-sm font-bold text-cyber-accentBlue">
                        {previewData.dataset.columns_metadata?.filter((c) => c.suggested_role === 'feature').length || 0}
                      </span>
                    </div>
                    <div className="p-3 bg-cyber-surface rounded-lg border border-cyber-border">
                      <span className="text-cyber-textMuted block text-[10px] uppercase">Validation Status</span>
                      <span className="font-mono text-sm font-bold text-emerald-400 flex items-center space-x-1">
                        <CheckCircle2 className="w-3.5 h-3.5" />
                        <span>Ready for ML</span>
                      </span>
                    </div>
                  </div>

                  {/* Preview Table */}
                  <div>
                    <h4 className="text-xs font-bold uppercase tracking-wider text-cyber-textSecondary mb-2">
                      Dataset Preview (First {previewData.preview_rows.length} Records)
                    </h4>
                    <div className="overflow-x-auto border border-cyber-border rounded-lg max-h-72">
                      <table className="w-full text-left text-xs border-collapse">
                        <thead className="bg-cyber-surface sticky top-0">
                          <tr className="border-b border-cyber-border text-cyber-textMuted text-[10px] uppercase font-semibold">
                            {previewData.dataset.columns_metadata?.map((col) => (
                              <th key={col.name} className="py-2 px-3 whitespace-nowrap">
                                <div>{col.name}</div>
                                <span className="text-[9px] text-cyber-accentBlue font-mono lowercase">
                                  {col.dtype} ({col.suggested_role})
                                </span>
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-cyber-border/40">
                          {previewData.preview_rows.map((row, i) => (
                            <tr key={i} className="hover:bg-cyber-surface/40 font-mono text-[11px]">
                              {previewData.dataset.columns_metadata?.map((col) => (
                                <td key={col.name} className="py-1.5 px-3 whitespace-nowrap text-cyber-textSecondary">
                                  {String(row[col.name] ?? '')}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>
              )}
            </>
          ) : (
            <div className="py-16 text-center text-cyber-textMuted text-xs">
              Select or upload a dataset to inspect its structure and run the ML pipeline.
            </div>
          )}
        </div>
      </div>

      {/* Analysis Result Banner */}
      {analysisResult && (
        <div className="cyber-card p-5 border-emerald-500/40 bg-emerald-950/10 space-y-3">
          <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-2">
            <div>
              <h3 className="text-sm font-bold text-emerald-300 flex items-center space-x-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                <span>Analysis Complete — {analysisResult.pipeline_type}</span>
              </h3>
              <p className="text-xs text-cyber-textSecondary mt-0.5">
                Evaluated {analysisResult.total_records.toLocaleString()} traffic records in {analysisResult.execution_time_seconds} seconds.
              </p>
            </div>
            <button
              type="button"
              onClick={() => {
                void api.downloadExportCsv(analysisResult.id).catch((err: unknown) => {
                  alert(`Could not download the CSV: ${err instanceof Error ? err.message : 'Request failed.'}`);
                });
              }}
              className="flex items-center space-x-1.5 px-3 py-1.5 bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg text-xs font-semibold transition"
            >
              <Download className="w-3.5 h-3.5" />
              <span>Export Results CSV</span>
            </button>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-xs pt-2">
            <div className="p-2.5 bg-cyber-bg/80 rounded border border-cyber-border">
              <span className="text-cyber-textMuted block text-[10px]">Anomalies Detected</span>
              <span className="font-mono text-base font-bold text-red-400">
                {analysisResult.anomalies_detected.toLocaleString()}
              </span>
            </div>
            <div className="p-2.5 bg-cyber-bg/80 rounded border border-cyber-border">
              <span className="text-cyber-textMuted block text-[10px]">High-Risk Alerts</span>
              <span className="font-mono text-base font-bold text-orange-400">
                {analysisResult.high_risk_count.toLocaleString()}
              </span>
            </div>
            <div className="p-2.5 bg-cyber-bg/80 rounded border border-cyber-border">
              <span className="text-cyber-textMuted block text-[10px]">Medium-Risk Alerts</span>
              <span className="font-mono text-base font-bold text-amber-400">
                {analysisResult.medium_risk_count.toLocaleString()}
              </span>
            </div>
            <div className="p-2.5 bg-cyber-bg/80 rounded border border-cyber-border">
              <span className="text-cyber-textMuted block text-[10px]">Execution Time</span>
              <span className="font-mono text-base font-bold text-blue-400">
                {analysisResult.execution_time_seconds}s
              </span>
            </div>
          </div>
        </div>
      )}

      {/* Run Analysis Modal */}
      {showRunModal && selectedDataset && (
        <div className="fixed inset-0 bg-black/70 backdrop-blur-sm z-50 flex items-center justify-center p-4">
          <div className="cyber-card p-6 w-full max-w-lg bg-cyber-card border-cyber-borderGlow space-y-5">
            <div className="flex justify-between items-center border-b border-cyber-border pb-3">
              <h3 className="text-base font-bold text-white flex items-center space-x-2">
                <Sliders className="w-4 h-4 text-cyber-accentBlue" />
                <span>Configure ML Analysis Pipeline</span>
              </h3>
              <button
                onClick={() => setShowRunModal(false)}
                className="text-cyber-textMuted hover:text-white text-xs"
              >
                ✕
              </button>
            </div>

            <div className="space-y-4 text-xs">
              <div>
                <label className="block text-cyber-textSecondary mb-1 font-semibold">Analysis Mode</label>
                <select
                  value={analysisMode}
                  onChange={(e) => {
                    const mode = e.target.value;
                    if (mode === 'supervised' || mode === 'unsupervised' || mode === 'hybrid') {
                      setAnalysisMode(mode);
                      setAnalysisError(null);
                    }
                  }}
                  className="w-full p-2 bg-cyber-surface border border-cyber-border rounded-lg text-white"
                >
                  <option value="unsupervised">Unsupervised — Isolation Forest only</option>
                  <option value="supervised">Supervised — trained classifier only</option>
                  <option value="hybrid">Hybrid — Isolation Forest + trained classifier</option>
                </select>
                <p className="text-[10px] text-cyber-textMuted mt-1">
                  {analysisMode === 'unsupervised' &&
                    'Fits Isolation Forest on this dataset. Recognized labels are excluded automatically; select a custom ground-truth label below.'}
                  {analysisMode === 'supervised' &&
                    'Uses only the selected trained classifier. Its training labels must include a recognized benign class; the score is an uncalibrated model estimate.'}
                  {analysisMode === 'hybrid' &&
                    'Combines classifier non-benign predictions with Isolation Forest outliers. The priority score is the maximum of their distinct scores, not a calibrated probability.'}
                  {analysisMode !== 'supervised' &&
                    'Selected features apply to the Isolation Forest branch. No mode is chosen automatically.'}
                  {analysisMode === 'supervised' &&
                    'This mode uses the selected model’s stored feature pipeline.'}
                </p>
              </div>

              {analysisMode !== 'supervised' && (
                <div>
                  <label
                    htmlFor="analysis-label-column"
                    className="block text-cyber-textSecondary mb-1 font-semibold"
                  >
                    Ground-truth label column to exclude (optional)
                  </label>
                  <select
                    id="analysis-label-column"
                    value={labelColumn}
                    onChange={(event) => setLabelColumn(event.target.value)}
                    className="w-full p-2 bg-cyber-surface border border-cyber-border rounded-lg text-white"
                  >
                    <option value="">Auto-detect recognized labels</option>
                    {labelColumnOptions.map((column) => (
                      <option key={column.name} value={column.name}>
                        {column.name}
                      </option>
                    ))}
                  </select>
                  <p className="text-[10px] text-cyber-textMuted mt-1">
                    Choose a custom label when its name is not recognized. Leaving this blank cannot identify arbitrary custom labels.
                  </p>
                </div>
              )}

              {(analysisMode === 'hybrid' || analysisMode === 'supervised') && models.length > 0 && (
                <div>
                  <label className="block text-cyber-textSecondary mb-1 font-semibold">Trained Classifier</label>
                  <select
                    value={selectedModelId}
                    onChange={(e) => setSelectedModelId(e.target.value)}
                    className="w-full p-2 bg-cyber-surface border border-cyber-border rounded-lg text-white"
                  >
                    <option value="">Select trained model...</option>
                    {models.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name} (Acc: {m.accuracy ? `${(m.accuracy * 100).toFixed(1)}%` : 'N/A'})
                      </option>
                    ))}
                  </select>
                </div>
              )}
              {(analysisMode === 'hybrid' || analysisMode === 'supervised') && models.length === 0 && (
                <p className="text-[11px] text-amber-300" role="status">
                  No trained classifier is available. Train a classifier with labeled benign and non-benign traffic first.
                </p>
              )}

              {analysisMode !== 'supervised' && (
              <div>
                <div className="flex justify-between items-center mb-1">
                  <label className="text-cyber-textSecondary font-semibold">
                    Isolation Forest Contamination Estimate:
                  </label>
                  <span className="font-mono text-cyber-accentBlue font-bold">{(contamination * 100).toFixed(0)}%</span>
                </div>
                <input
                  type="range"
                  min="0.01"
                  max="0.25"
                  step="0.01"
                  value={contamination}
                  onChange={(e) => setContamination(parseFloat(e.target.value))}
                  className="w-full accent-indigo-500"
                />
                <span className="text-[10px] text-cyber-textMuted block mt-1">
                  Used only by the Isolation Forest branch; it does not change classifier predictions.
                </span>
              </div>
              )}
            </div>

            {analysisError && (
              <p className="text-xs text-red-300" role="alert">
                Analysis failed: {analysisError}
              </p>
            )}

            <div className="flex justify-end space-x-3 pt-3 border-t border-cyber-border">
              <button
                onClick={() => setShowRunModal(false)}
                className="px-4 py-2 border border-cyber-border rounded-lg text-xs text-cyber-textSecondary hover:text-white"
              >
                Cancel
              </button>
              <button
                onClick={handleRunAnalysis}
                disabled={
                  analyzing ||
                  !selectedDataset.available ||
                  ((analysisMode === 'supervised' || analysisMode === 'hybrid') &&
                    !selectedModelId)
                }
                className="flex items-center space-x-2 px-5 py-2 bg-gradient-to-r from-blue-600 to-indigo-600 text-white rounded-lg text-xs font-semibold hover:from-blue-500 hover:to-indigo-500 transition shadow-glow"
              >
                <Play className={`w-3.5 h-3.5 ${analyzing ? 'animate-spin' : ''}`} />
                <span>{analyzing ? 'Processing Dataset...' : 'Execute Analysis'}</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
