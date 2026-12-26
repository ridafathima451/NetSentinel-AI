import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { TrafficAnalysis } from './TrafficAnalysis'

const apiMocks = vi.hoisted(() => ({
  getDatasets: vi.fn(),
  getModels: vi.fn(),
  previewDataset: vi.fn(),
  runAnalysis: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getDatasets: apiMocks.getDatasets,
    getModels: apiMocks.getModels,
    previewDataset: apiMocks.previewDataset,
    runAnalysis: apiMocks.runAnalysis,
  },
}))

describe('TrafficAnalysis dataset availability', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('distinguishes an unavailable historical dataset and disables file actions', async () => {
    const availableDataset = {
      id: 'available-dataset',
      filename: 'traffic.csv',
      original_filename: 'Traffic Dataset',
      file_size_bytes: 64,
      row_count: 1,
      column_count: 3,
      has_labels: false,
      has_ips: true,
      has_timestamps: false,
      created_at: '2026-01-01T00:00:00Z',
      columns_metadata: [],
      available: true,
      availability_reason: null,
    }
    const unavailableDataset = {
      ...availableDataset,
      id: 'live-monitoring-stream',
      filename: 'live_stream.pcap',
      original_filename: 'Live Network Stream',
      row_count: 0,
      file_size_bytes: 0,
      available: false,
      availability_reason: 'Dataset file is outside the configured storage root.',
    }
    apiMocks.getDatasets.mockResolvedValue([availableDataset, unavailableDataset])
    apiMocks.getModels.mockResolvedValue([])
    apiMocks.previewDataset.mockResolvedValue({
      dataset: availableDataset,
      preview_rows: [{ Bytes: 120 }],
      total_rows: 1,
      total_columns: 3,
      missing_summary: {},
      duplicate_rows_count: 0,
    })

    render(<TrafficAnalysis />)

    expect(await screen.findAllByText('Traffic Dataset')).toHaveLength(2)
    expect(screen.getByText('Live Network Stream')).toBeTruthy()
    fireEvent.click(screen.getByText('Live Network Stream'))

    expect((await screen.findByRole('alert')).textContent).toContain(
      'Historical Live Network Stream placeholder. Its PCAP file is missing from configured storage.',
    )
    expect(
      (screen.getByRole('button', { name: /Run ML Pipeline/ }) as HTMLButtonElement).disabled,
    ).toBe(true)
    expect(
      (screen.getByTitle('Unavailable dataset history is preserved') as HTMLButtonElement).disabled,
    ).toBe(true)
    expect(screen.queryByText('0 rows')).toBeNull()
    expect(apiMocks.previewDataset).toHaveBeenCalledTimes(1)
    expect(apiMocks.previewDataset).toHaveBeenCalledWith('available-dataset')
  })

  it('shows a visible error and retry action when initial dataset loading fails', async () => {
    apiMocks.getDatasets.mockRejectedValue(new Error('Dataset API unavailable'))
    apiMocks.getModels.mockResolvedValue([])

    render(<TrafficAnalysis />)

    expect((await screen.findByRole('alert')).textContent).toContain(
      'Dataset API unavailable',
    )
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
  })

  it.each([
    ['unsupervised', false],
    ['supervised', true],
    ['hybrid', true],
  ] as const)('sends an explicit %s request without changing its semantics', async (mode, needsModel) => {
    const dataset = {
      id: 'analysis-dataset',
      filename: 'traffic.csv',
      original_filename: 'Traffic Dataset',
      file_size_bytes: 64,
      row_count: 40,
      column_count: 3,
      has_labels: true,
      has_ips: false,
      has_timestamps: false,
      created_at: '2026-01-01T00:00:00Z',
      columns_metadata: [],
      available: true,
      availability_reason: null,
    }
    apiMocks.getDatasets.mockResolvedValue([dataset])
    apiMocks.getModels.mockResolvedValue([{
      id: 'model-1',
      name: 'Traffic Classifier',
      accuracy: 0.9,
    }])
    apiMocks.previewDataset.mockResolvedValue({
      dataset,
      preview_rows: [{ 'Feature One': 1, 'Feature Two': 2 }],
      total_rows: 40,
      total_columns: 3,
      missing_summary: {},
      duplicate_rows_count: 0,
    })
    apiMocks.runAnalysis.mockResolvedValue({
      id: 'job-1',
      dataset_id: dataset.id,
      pipeline_type: mode,
      status: 'COMPLETED',
      total_records: 40,
      anomalies_detected: 2,
      high_risk_count: 0,
      medium_risk_count: 0,
      low_risk_count: 2,
      execution_time_seconds: 0.1,
      summary_metrics: {},
      created_at: '2026-01-01T00:00:00Z',
    })

    render(<TrafficAnalysis />)
    await screen.findAllByText('Traffic Dataset')
    fireEvent.click(screen.getByRole('button', { name: /Run ML Pipeline/ }))

    const modeSelect = screen.getByText('Analysis Mode').parentElement?.querySelector('select')
    expect(modeSelect).not.toBeNull()
    fireEvent.change(modeSelect as HTMLSelectElement, { target: { value: mode } })

    if (needsModel) {
      fireEvent.change(screen.getByDisplayValue('Select trained model...'), {
        target: { value: 'model-1' },
      })
    }
    fireEvent.click(screen.getByRole('button', { name: 'Execute Analysis' }))

    await vi.waitFor(() => expect(apiMocks.runAnalysis).toHaveBeenCalledTimes(1))
    const request = apiMocks.runAnalysis.mock.calls[0][0]
    expect(request.mode).toBe(mode)
    expect(request.model_id).toBe(needsModel ? 'model-1' : undefined)
    expect(request.selected_features).toBeUndefined()
    expect(request.contamination).toBe(needsModel && mode === 'supervised' ? undefined : 0.05)
  })

  it('lets users explicitly exclude a custom ground-truth label from unsupervised analysis', async () => {
    const dataset = {
      id: 'custom-label-dataset',
      filename: 'custom-label.csv',
      original_filename: 'Custom Label Dataset',
      file_size_bytes: 64,
      row_count: 40,
      column_count: 3,
      has_labels: true,
      has_ips: false,
      has_timestamps: false,
      created_at: '2026-01-01T00:00:00Z',
      columns_metadata: [
        { name: 'Feature One', suggested_role: 'feature' },
        { name: 'Feature Two', suggested_role: 'feature' },
        { name: 'attack_outcome', suggested_role: 'feature' },
      ],
      available: true,
      availability_reason: null,
    }
    apiMocks.getDatasets.mockResolvedValue([dataset])
    apiMocks.getModels.mockResolvedValue([])
    apiMocks.previewDataset.mockResolvedValue({
      dataset,
      preview_rows: [{
        'Feature One': 1,
        'Feature Two': 2,
        attack_outcome: 'BENIGN',
      }],
      total_rows: 40,
      total_columns: 3,
      missing_summary: {},
      duplicate_rows_count: 0,
    })
    apiMocks.runAnalysis.mockResolvedValue({
      id: 'job-1',
      dataset_id: dataset.id,
      pipeline_type: 'Unsupervised (Isolation Forest)',
      status: 'COMPLETED',
      total_records: 40,
      anomalies_detected: 2,
      high_risk_count: 0,
      medium_risk_count: 0,
      low_risk_count: 2,
      execution_time_seconds: 0.1,
      summary_metrics: {},
      created_at: '2026-01-01T00:00:00Z',
    })

    render(<TrafficAnalysis />)
    await screen.findAllByText('Custom Label Dataset')
    fireEvent.click(screen.getByRole('button', { name: /Run ML Pipeline/ }))
    fireEvent.change(screen.getByLabelText('Ground-truth label column to exclude (optional)'), {
      target: { value: 'attack_outcome' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Execute Analysis' }))

    await vi.waitFor(() => expect(apiMocks.runAnalysis).toHaveBeenCalledTimes(1))
    const request = apiMocks.runAnalysis.mock.calls[0][0]
    expect(request.label_column).toBe('attack_outcome')
    expect(request.selected_features).not.toContain('attack_outcome')
  })

  it('explains that supervised analysis needs a classifier instead of silently falling back', async () => {
    const dataset = {
      id: 'analysis-dataset',
      filename: 'traffic.csv',
      original_filename: 'Traffic Dataset',
      file_size_bytes: 64,
      row_count: 40,
      column_count: 3,
      has_labels: true,
      has_ips: false,
      has_timestamps: false,
      created_at: '2026-01-01T00:00:00Z',
      columns_metadata: [],
      available: true,
      availability_reason: null,
    }
    apiMocks.getDatasets.mockResolvedValue([dataset])
    apiMocks.getModels.mockResolvedValue([])
    apiMocks.previewDataset.mockResolvedValue({
      dataset,
      preview_rows: [],
      total_rows: 40,
      total_columns: 3,
      missing_summary: {},
      duplicate_rows_count: 0,
    })

    render(<TrafficAnalysis />)
    await screen.findAllByText('Traffic Dataset')
    fireEvent.click(screen.getByRole('button', { name: /Run ML Pipeline/ }))
    const modeSelect = screen.getByText('Analysis Mode').parentElement?.querySelector('select')
    fireEvent.change(modeSelect as HTMLSelectElement, { target: { value: 'supervised' } })

    expect(screen.getByRole('status').textContent).toContain('No trained classifier')
    expect((screen.getByRole('button', { name: 'Execute Analysis' }) as HTMLButtonElement).disabled).toBe(true)
    expect(apiMocks.runAnalysis).not.toHaveBeenCalled()
  })
})
