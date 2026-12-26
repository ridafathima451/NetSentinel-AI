import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { IncidentInvestigation } from './IncidentInvestigation'

const apiMocks = vi.hoisted(() => ({
  getInvestigations: vi.fn(),
  autoCorrelateAlerts: vi.fn(),
  addInvestigationNote: vi.fn(),
  updateInvestigation: vi.fn(),
}))

vi.mock('../services/api', () => ({
  api: {
    getInvestigations: apiMocks.getInvestigations,
    autoCorrelateAlerts: apiMocks.autoCorrelateAlerts,
    addInvestigationNote: apiMocks.addInvestigationNote,
    updateInvestigation: apiMocks.updateInvestigation,
  },
}))

describe('IncidentInvestigation API states', () => {
  afterEach(() => {
    cleanup()
    vi.clearAllMocks()
  })

  it('shows an initial load failure and retries into the empty state', async () => {
    apiMocks.getInvestigations
      .mockRejectedValueOnce(new Error('Investigation API unavailable'))
      .mockResolvedValueOnce([])

    render(<IncidentInvestigation />)

    expect((await screen.findByRole('alert')).textContent).toContain(
      'Unable to load investigations: Investigation API unavailable',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText(/No active incidents yet/)).toBeTruthy()
    expect(apiMocks.getInvestigations).toHaveBeenCalledTimes(2)
  })
})
