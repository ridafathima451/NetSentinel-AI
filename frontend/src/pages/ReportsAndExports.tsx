import React, { useEffect, useRef, useState } from 'react';
import { ExternalLink, FileSpreadsheet, FileText, Printer } from 'lucide-react';
import { api } from '../services/api';
import { ReportHistoryItem } from '../types';

function getCsvDownloadError(error: unknown): string {
  const message = error instanceof Error ? error.message.toLowerCase() : '';
  if (message.includes('missing')) {
    return 'This CSV export is unavailable because its file is missing from storage.';
  }
  if (message.includes('outside configured report storage')) {
    return 'This CSV export is unavailable because its file is outside the configured report storage.';
  }
  if (message.includes('only after analysis completes')) {
    return 'This CSV export is not ready because analysis has not completed.';
  }
  if (message.includes('sign in')) {
    return 'Your session may have expired. Sign in again to download this export.';
  }
  return 'Could not download this CSV export. Try again later.';
}

function getHtmlReportError(error: unknown): string {
  const message = error instanceof Error ? error.message.toLowerCase() : '';
  if (message.includes('only after analysis completes')) {
    return 'The HTML report is not ready because analysis has not completed.';
  }
  if (message.includes('analysis job not found')) {
    return 'This analysis record is no longer available.';
  }
  if (message.includes('sign in')) {
    return 'Your session may have expired. Sign in again to open this report.';
  }
  return 'Could not load the HTML report. Try again later.';
}

function displayName(item: ReportHistoryItem): string {
  return item.dataset_name || `Dataset ${item.dataset_id.slice(0, 8)}`;
}

export const ReportsAndExports: React.FC = () => {
  const [history, setHistory] = useState<ReportHistoryItem[]>([]);
  const [selectedAnalysisId, setSelectedAnalysisId] = useState('');
  const [htmlPreview, setHtmlPreview] = useState<{ analysisId: string; url: string } | null>(null);
  const reportObjectUrls = useRef(new Set<string>());
  const [htmlError, setHtmlError] = useState<{ analysisId: string; message: string } | null>(null);
  const [historyLoading, setHistoryLoading] = useState(true);
  const [downloading, setDownloading] = useState(false);
  const [historyError, setHistoryError] = useState('');
  const [downloadError, setDownloadError] = useState<{ analysisId: string; message: string } | null>(null);

  useEffect(() => {
    let active = true;
    api.getReportHistory()
      .then((items) => {
        if (!active) return;
        setHistory(items);
        const firstAvailable = items.find((item) => item.html_report_available) || items[0];
        setSelectedAnalysisId(firstAvailable?.id || '');
      })
      .catch(() => {
        if (active) setHistoryError('Could not load report history. Try again later.');
      })
      .finally(() => {
        if (active) setHistoryLoading(false);
      });

    return () => {
      active = false;
    };
  }, []);

  const selectedAnalysis = history.find((item) => item.id === selectedAnalysisId);
  const htmlPreviewUrl = htmlPreview?.analysisId === selectedAnalysisId ? htmlPreview.url : '';
  const visibleReportError = htmlError?.analysisId === selectedAnalysisId
    ? htmlError.message
    : downloadError?.analysisId === selectedAnalysisId
      ? downloadError.message
      : '';
  const reportLoading = Boolean(
    selectedAnalysis?.html_report_available
    && !htmlPreviewUrl
    && htmlError?.analysisId !== selectedAnalysisId,
  );

  useEffect(() => {
    let active = true;

    if (!selectedAnalysis?.html_report_available) {
      return () => {
        active = false;
      };
    }

    api.getHtmlReport(selectedAnalysis.id)
      .then((blob) => {
        const objectUrl = URL.createObjectURL(blob);
        if (active) {
          reportObjectUrls.current.add(objectUrl);
          setHtmlPreview({ analysisId: selectedAnalysis.id, url: objectUrl });
        } else {
          URL.revokeObjectURL(objectUrl);
        }
      })
      .catch((error: unknown) => {
        if (active) {
          setHtmlError({
            analysisId: selectedAnalysis.id,
            message: getHtmlReportError(error),
          });
        }
      });

    return () => {
      active = false;
    };
  }, [selectedAnalysis]);

  useEffect(() => () => {
    reportObjectUrls.current.forEach((url) => URL.revokeObjectURL(url));
  }, []);

  const downloadCsv = async () => {
    if (!selectedAnalysis?.csv_export_available) return;
    setDownloading(true);
    setDownloadError(null);
    try {
      await api.downloadExportCsv(selectedAnalysis.id);
    } catch (error: unknown) {
      setDownloadError({
        analysisId: selectedAnalysis.id,
        message: getCsvDownloadError(error),
      });
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-xl font-bold text-white tracking-tight">Reports & Exports</h2>
        <p className="text-xs text-cyber-textSecondary mt-0.5">
          Review generated HTML reports and download CSV exports that are still available.
        </p>
      </div>

      {historyError && <p role="alert" className="text-sm text-red-300">{historyError}</p>}
      {visibleReportError && <p role="alert" className="text-sm text-red-300">{visibleReportError}</p>}

      <section className="cyber-card p-5 space-y-4" aria-labelledby="report-history-title">
        <h3 id="report-history-title" className="text-sm font-semibold text-white">Analysis history</h3>
        {historyLoading ? (
          <p className="text-xs text-cyber-textMuted">Loading analysis history...</p>
        ) : historyError ? (
          <p className="text-xs text-cyber-textMuted">Report history could not be displayed.</p>
        ) : history.length === 0 ? (
          <p className="text-xs text-cyber-textMuted">No analysis history is available yet.</p>
        ) : (
          <ul className="space-y-2">
            {history.map((item) => (
              <li key={item.id}>
                <button
                  type="button"
                  aria-pressed={selectedAnalysisId === item.id}
                  onClick={() => {
                    setSelectedAnalysisId(item.id);
                    setHtmlError(null);
                    setDownloadError(null);
                  }}
                  className={`w-full rounded-lg border p-3 text-left transition ${
                    selectedAnalysisId === item.id
                      ? 'border-cyber-accent bg-cyber-accent/10'
                      : 'border-cyber-border hover:border-cyber-accent'
                  }`}
                >
                  <span className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-sm font-medium text-white">{displayName(item)}</span>
                    <span className="text-xs text-cyber-textSecondary">{item.status}</span>
                  </span>
                  <span className="mt-1 block text-xs text-cyber-textMuted">
                    {item.total_records.toLocaleString()} records · {item.anomalies_detected.toLocaleString()} anomalies ·{' '}
                    {new Date(item.created_at).toLocaleString()}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {selectedAnalysis && (
        <section className="cyber-card p-5 space-y-5" aria-labelledby="selected-report-title">
          <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
            <div>
              <h3 id="selected-report-title" className="text-sm font-semibold text-white">
                {displayName(selectedAnalysis)}
              </h3>
              <p className="text-xs text-cyber-textSecondary mt-1">
                {selectedAnalysis.pipeline_type} · {selectedAnalysis.status}
              </p>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {selectedAnalysis.csv_export_available ? (
                <button
                  type="button"
                  onClick={() => void downloadCsv()}
                  disabled={downloading}
                  className="flex items-center gap-2 px-3 py-1.5 bg-cyber-card border border-cyber-border hover:border-cyber-accent text-white rounded-lg text-xs font-semibold transition disabled:opacity-60"
                >
                  <FileSpreadsheet className="w-3.5 h-3.5 text-cyber-accentBlue" />
                  <span>{downloading ? 'Downloading...' : 'Download CSV'}</span>
                </button>
              ) : (
                <span className="text-xs text-cyber-textMuted">
                  CSV unavailable: {selectedAnalysis.csv_export_reason || 'No export file is available.'}
                </span>
              )}
              {htmlPreviewUrl && (
                <a
                  href={htmlPreviewUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="flex items-center gap-2 px-3 py-1.5 bg-gradient-to-r from-blue-600 to-indigo-600 text-white rounded-lg text-xs font-semibold"
                >
                  <Printer className="w-3.5 h-3.5" />
                  <span>Open HTML Report</span>
                  <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>
          </div>

          {!selectedAnalysis.html_report_available && (
            <p className="text-xs text-cyber-textMuted">
              HTML report unavailable: {selectedAnalysis.html_report_reason || 'No report is available.'}
            </p>
          )}
          {reportLoading ? (
            <div className="p-12 text-center text-cyber-textMuted text-xs">
              Loading HTML report...
            </div>
          ) : htmlPreviewUrl ? (
            <div className="space-y-3">
              <div className="flex items-center gap-2 text-xs text-cyber-textSecondary">
                <FileText className="w-4 h-4 text-cyber-accentBlue" />
                <span>HTML report preview</span>
              </div>
              <div className="border border-cyber-border rounded-lg overflow-hidden h-[650px] bg-white">
                <iframe src={htmlPreviewUrl} title="Incident Report Preview" className="w-full h-full" />
              </div>
            </div>
          ) : selectedAnalysis.html_report_available && !visibleReportError ? (
            <p className="text-xs text-cyber-textMuted">The HTML report is not currently available.</p>
          ) : null}
        </section>
      )}
    </div>
  );
};
