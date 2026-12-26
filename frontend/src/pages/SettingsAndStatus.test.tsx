import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { SettingsAndStatus } from './SettingsAndStatus'

const apiMocks = vi.hoisted(() => ({
  getSystemStatus: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getSystemStatus: apiMocks.getSystemStatus,
  },
}))

describe('SettingsAndStatus', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('renders when the backend omits the optional connector list', async () => {
    apiMocks.getSystemStatus.mockResolvedValue({
      project_name: 'NetSentinel AI',
      version: '1.0.0',
      database: { type: 'sqlite', connected: true },
      inventory: {
        datasets_count: 1,
        trained_models_count: 0,
        analyses_executed: 0,
        total_alerts: 0,
      },
      integrations: {
        gemini_api_configured: false,
        gemini_model: 'None (Local Fallback Active)',
      },
      monitoring: { is_enabled: false, status: 'DISCONNECTED' },
      limitations: [],
    })

    render(<SettingsAndStatus />)

    expect(await screen.findByRole('heading', { name: 'Settings & System Health' })).toBeTruthy()
    expect(await screen.findByText('No production connectors are configured.')).toBeTruthy()
    expect(screen.getByText('sqlite (Connected)')).toBeTruthy()
  })
})
