import { afterEach, describe, expect, it, vi } from 'vitest'

vi.mock('@supabase/supabase-js', () => ({
  createClient: vi.fn(),
}))

import { getPasswordRecoveryRedirectUrl, hasPasswordRecoveryCallback } from './auth'

describe('password recovery callback configuration', () => {
  afterEach(() => {
    window.history.replaceState({}, '', '/')
  })

  it('uses the local Vite callback URL in development', () => {
    expect(getPasswordRecoveryRedirectUrl()).toBe('http://127.0.0.1:5173/')
  })

  it('detects recovery callback markers in query and hash parameters', () => {
    window.history.replaceState({}, '', '/?type=recovery')
    expect(hasPasswordRecoveryCallback()).toBe(true)

    window.history.replaceState({}, '', '/#type=recovery')
    expect(hasPasswordRecoveryCallback()).toBe(true)

    window.history.replaceState({}, '', '/?type=signup')
    expect(hasPasswordRecoveryCallback()).toBe(false)
  })
})
