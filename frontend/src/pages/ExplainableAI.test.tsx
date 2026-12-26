import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ExplainableAI } from './ExplainableAI'

const apiMocks = vi.hoisted(() => ({
  getModels: vi.fn(),
  getAlerts: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getModels: apiMocks.getModels,
    getAlerts: apiMocks.getAlerts,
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

describe('ExplainableAI API states', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows an API error, supports retry, and provides empty evidence states', async () => {
    apiMocks.getModels
      .mockRejectedValueOnce(new Error('Model API unavailable'))
      .mockResolvedValueOnce([])
    apiMocks.getAlerts
      .mockResolvedValueOnce({ alerts: [], total: 0, total_pages: 1 })
      .mockResolvedValueOnce({ alerts: [], total: 0, total_pages: 1 })

    render(<ExplainableAI />)
    expect((await screen.findByRole('alert')).textContent).toContain('Model API unavailable')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))

    expect(await screen.findByText('No alerts available to explain.')).toBeTruthy()
    expect(screen.getByText(/No trained supervised models available/)).toBeTruthy()
  })
})
