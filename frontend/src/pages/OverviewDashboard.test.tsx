import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { OverviewDashboard } from './OverviewDashboard'

const apiMocks = vi.hoisted(() => ({
  getDashboardStats: vi.fn(),
  getAlerts: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getDashboardStats: apiMocks.getDashboardStats,
    getAlerts: apiMocks.getAlerts,
  },
}))

describe('OverviewDashboard', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('distinguishes completed totals from running analysis jobs', async () => {
    apiMocks.getDashboardStats.mockResolvedValue({
      total_records_analyzed: 125,
      total_anomalies_detected: 17,
      completed_records_analyzed: 125,
      completed_anomalies_detected: 17,
      running_analysis_jobs: 2,
      high_risk_alerts: 3,
      active_models_count: 1,
      datasets_count: 4,
      last_analysis_time: null,
      traffic_class_distribution: [],
      risk_level_distribution: [],
      anomaly_score_bins: [],
      timeline_trend: [],
    })
    apiMocks.getAlerts.mockResolvedValue({ alerts: [] })

    render(<OverviewDashboard onNavigate={vi.fn()} />)

    expect(await screen.findByText('Completed Records Analyzed')).toBeTruthy()
    expect(screen.getByText('Completed Anomalies Detected')).toBeTruthy()
    expect(screen.getByText('Running Analysis Jobs')).toBeTruthy()
    expect(screen.getByText('125')).toBeTruthy()
    expect(screen.getByText('17')).toBeTruthy()
    expect(screen.getByText('2')).toBeTruthy()
  })
})
