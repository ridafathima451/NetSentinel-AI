import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ReportsAndExports } from './ReportsAndExports';

const apiMocks = vi.hoisted(() => ({
  getReportHistory: vi.fn(),
  getHtmlReport: vi.fn(),
  downloadExportCsv: vi.fn(),
}));

vi.mock('../services/api', () => ({
  api: {
    getReportHistory: apiMocks.getReportHistory,
    getHtmlReport: apiMocks.getHtmlReport,
    downloadExportCsv: apiMocks.downloadExportCsv,
  },
}));

const availableExport = {
  id: 'available-analysis',
  dataset_id: 'dataset-available',
  dataset_name: 'Available Dataset',
  pipeline_type: 'Unsupervised (Isolation Forest)',
  status: 'COMPLETED',
  total_records: 25,
  anomalies_detected: 2,
  created_at: '2026-01-01T00:00:00Z',
  html_report_available: true,
  html_report_reason: null,
  csv_export_available: true,
  csv_export_reason: null,
};

const missingExport = {
  ...availableExport,
  id: 'missing-analysis',
  dataset_id: 'dataset-missing',
  dataset_name: 'Missing Export Dataset',
  csv_export_available: false,
  csv_export_reason: 'CSV export file is missing from configured storage.',
};

describe('ReportsAndExports', () => {
  beforeEach(() => {
    vi.stubGlobal('URL', {
      createObjectURL: vi.fn(() => 'blob:report'),
      revokeObjectURL: vi.fn(),
    });
    apiMocks.getHtmlReport.mockResolvedValue(new Blob(['<html>Report</html>']));
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    vi.unstubAllGlobals();
  });

  it('only offers downloads for exports the API reports as available', async () => {
    apiMocks.getReportHistory.mockResolvedValue([availableExport, missingExport]);

    render(<ReportsAndExports />);

    expect(await screen.findByRole('button', { name: /Download CSV/ })).toBeTruthy();
    expect(await screen.findByRole('link', { name: /Open HTML Report/ })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /Missing Export Dataset/ }));

    expect(await screen.findByText(/CSV unavailable: CSV export file is missing/)).toBeTruthy();
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: /Download CSV/ })).toBeNull();
    });
    expect(screen.getByRole('link', { name: /Open HTML Report/ })).toBeTruthy();
  });

  it('shows a friendly message when a previously available export fails to download', async () => {
    apiMocks.getReportHistory.mockResolvedValue([availableExport]);
    apiMocks.downloadExportCsv.mockRejectedValue(
      new Error('CSV export file is missing from configured storage.'),
    );

    render(<ReportsAndExports />);
    fireEvent.click(await screen.findByRole('button', { name: /Download CSV/ }));

    expect((await screen.findByRole('alert')).textContent).toContain(
      'This CSV export is unavailable because its file is missing from storage.',
    );
    expect(screen.queryByText(/outside\.csv/i)).toBeNull();
  });

  it('shows an explicit empty state when there is no report history', async () => {
    apiMocks.getReportHistory.mockResolvedValue([]);

    render(<ReportsAndExports />);

    expect(await screen.findByText('No analysis history is available yet.')).toBeTruthy();
  });
});
