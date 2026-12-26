import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { AIAssistant } from './AIAssistant'

const apiMocks = vi.hoisted(() => ({
  getAlerts: vi.fn(),
  queryAssistant: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getAlerts: apiMocks.getAlerts,
    queryAssistant: apiMocks.queryAssistant,
  },
}))

describe('AIAssistant API states', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('surfaces alert-context and assistant-request failures with recovery actions', async () => {
    apiMocks.getAlerts
      .mockRejectedValueOnce(new Error('Alert API unavailable'))
      .mockResolvedValueOnce({ alerts: [], total: 0, total_pages: 1 })
    apiMocks.queryAssistant.mockRejectedValue(new Error('Assistant service unavailable'))

    render(<AIAssistant />)
    expect((await screen.findByRole('alert')).textContent).toContain('Alert API unavailable')
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/No alerts available; system-wide analysis remains available/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Generate Grounded Triage Plan' }))
    expect((await screen.findByRole('alert')).textContent).toContain('Assistant service unavailable')
  })
})
