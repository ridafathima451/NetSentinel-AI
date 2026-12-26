import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ModelTraining } from './ModelTraining'

const apiMocks = vi.hoisted(() => ({
  getDatasets: vi.fn(),
  getModels: vi.fn(),
  trainModel: vi.fn(),
  deleteModel: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getDatasets: apiMocks.getDatasets,
    getModels: apiMocks.getModels,
    trainModel: apiMocks.trainModel,
    deleteModel: apiMocks.deleteModel,
  },
}))

vi.mock('recharts', () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  BarChart: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Bar: () => <div />,
  XAxis: () => <div />,
  YAxis: () => <div />,
  Tooltip: () => <div />,
}))

const dataset = {
  id: 'labeled-data',
  filename: 'traffic.csv',
  original_filename: 'Traffic CSV',
  file_size_bytes: 512,
  row_count: 40,
  column_count: 3,
  has_labels: true,
  has_ips: false,
  has_timestamps: false,
  created_at: '2026-01-01T00:00:00Z',
  columns_metadata: [
    { name: 'Feature One', dtype: 'float', missing_count: 0, is_numeric: true, unique_count: 40, sample_values: [], suggested_role: 'feature' },
    { name: 'Feature Two', dtype: 'float', missing_count: 0, is_numeric: true, unique_count: 7, sample_values: [], suggested_role: 'feature' },
    { name: 'Label', dtype: 'object', missing_count: 0, is_numeric: false, unique_count: 2, sample_values: [], suggested_role: 'target' },
  ],
  available: true,
  availability_reason: null,
}

describe('ModelTraining API states', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows a missing-label training failure in the page', async () => {
    apiMocks.getDatasets.mockResolvedValue([dataset])
    apiMocks.getModels.mockResolvedValue([])
    apiMocks.trainModel.mockRejectedValue(
      new Error("Target label column 'Label' contains missing or blank labels. Clean or remove unlabeled rows before training."),
    )

    render(<ModelTraining />)
    await screen.findByText(/No trained classifier is available/)
    fireEvent.click(await screen.findByRole('button', { name: 'Train Model & Benchmark' }))

    expect((await screen.findByRole('alert')).textContent).toContain(
      'contains missing or blank labels',
    )
  })

  it('shows load errors with retry and communicates an empty model list', async () => {
    apiMocks.getDatasets
      .mockRejectedValueOnce(new Error('Dataset API unavailable'))
      .mockResolvedValueOnce([])
    apiMocks.getModels
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([])

    render(<ModelTraining />)
    expect((await screen.findByRole('alert')).textContent).toContain('Dataset API unavailable')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

    expect(await screen.findByText(/No available datasets/)).toBeTruthy()
    expect(screen.getByText(/No trained classifier is available/)).toBeTruthy()
  })
})
