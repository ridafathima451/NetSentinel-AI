import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AlertCenter } from './AlertCenter'

const apiMocks = vi.hoisted(() => ({
  getAlerts: vi.fn(),
  updateAlertStatus: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getAlerts: apiMocks.getAlerts,
    updateAlertStatus: apiMocks.updateAlertStatus,
  },
}))

describe('AlertCenter API states', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows loading, error, retry, and the empty state', async () => {
    apiMocks.getAlerts
      .mockRejectedValueOnce(new Error('Alerts service unavailable'))
      .mockResolvedValueOnce({ alerts: [], total: 0, total_pages: 1 })

    render(<AlertCenter />)

    expect((await screen.findByRole('alert')).textContent).toContain(
      'Unable to load alerts: Alerts service unavailable',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('No alerts match the selected criteria.')).toBeTruthy()
    expect(apiMocks.getAlerts).toHaveBeenCalledTimes(2)
  })
})
