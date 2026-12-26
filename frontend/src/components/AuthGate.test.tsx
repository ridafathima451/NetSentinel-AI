import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Session } from '@supabase/supabase-js'
import { AuthGate } from './AuthGate'

const authMocks = vi.hoisted(() => ({
  getSession: vi.fn(),
  onAuthStateChange: vi.fn(),
  signInWithPassword: vi.fn(),
  resetPasswordForEmail: vi.fn(),
  updateUser: vi.fn(),
  getPasswordRecoveryRedirectUrl: vi.fn(),
}))

vi.mock('../auth', () => ({
  authConfigurationError: null,
  getPasswordRecoveryRedirectUrl: authMocks.getPasswordRecoveryRedirectUrl,
  hasPasswordRecoveryCallback: () => false,
  supabase: {
    auth: {
      getSession: authMocks.getSession,
      onAuthStateChange: authMocks.onAuthStateChange,
      signInWithPassword: authMocks.signInWithPassword,
      resetPasswordForEmail: authMocks.resetPasswordForEmail,
      updateUser: authMocks.updateUser,
    },
  },
}))

describe('AuthGate password recovery', () => {
  let authListener: ((event: string, session: Session | null) => void) | undefined

  beforeEach(() => {
    authListener = undefined
    authMocks.getSession.mockResolvedValue({ data: { session: null }, error: null })
    authMocks.onAuthStateChange.mockImplementation(
      (callback: (event: string, session: Session | null) => void) => {
        authListener = callback
        return { data: { subscription: { unsubscribe: vi.fn() } } }
      },
    )
    authMocks.signInWithPassword.mockResolvedValue({ error: null })
    authMocks.resetPasswordForEmail.mockResolvedValue({ error: null })
    authMocks.updateUser.mockResolvedValue({ error: null })
    authMocks.getPasswordRecoveryRedirectUrl.mockReturnValue('http://127.0.0.1:5173/')
  })

  afterEach(() => {
    cleanup()
  })

  it('sends a reset email to the local recovery callback', async () => {
    render(<AuthGate>Protected app</AuthGate>)
    await screen.findByRole('button', { name: 'Sign in' })
    fireEvent.click(screen.getByRole('button', { name: 'Forgot password?' }))
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'owner@example.test' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send reset link' }))

    await screen.findByText('If an account exists for that email, a password reset link has been sent.')
    expect(authMocks.resetPasswordForEmail).toHaveBeenCalledWith('owner@example.test', {
      redirectTo: 'http://127.0.0.1:5173/',
    })
  })

  it('shows the password update form for a recovery event', async () => {
    render(<AuthGate>Protected app</AuthGate>)
    await screen.findByRole('button', { name: 'Sign in' })
    authListener?.('PASSWORD_RECOVERY', null)

    expect(await screen.findByRole('heading', { name: 'Set a new password' })).toBeTruthy()
  })

  it('rejects mismatched confirmation without calling Supabase', async () => {
    render(<AuthGate>Protected app</AuthGate>)
    await screen.findByRole('button', { name: 'Sign in' })
    authListener?.('PASSWORD_RECOVERY', null)

    fireEvent.change(await screen.findByLabelText('New password', { exact: true }), { target: { value: 'new-password' } })
    fireEvent.change(screen.getByLabelText('Confirm new password', { exact: true }), { target: { value: 'different-password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Update password' }))

    expect((await screen.findByRole('alert')).textContent).toContain('The passwords do not match.')
    expect(authMocks.updateUser).not.toHaveBeenCalled()
  })

  it('updates the password and displays a success message', async () => {
    render(<AuthGate>Protected app</AuthGate>)
    await screen.findByRole('button', { name: 'Sign in' })
    authListener?.('PASSWORD_RECOVERY', null)

    fireEvent.change(await screen.findByLabelText('New password', { exact: true }), { target: { value: 'new-password' } })
    fireEvent.change(screen.getByLabelText('Confirm new password', { exact: true }), { target: { value: 'new-password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Update password' }))

    expect((await screen.findByRole('status')).textContent).toContain('Your password has been updated.')
    expect(authMocks.updateUser).toHaveBeenCalledWith({ password: 'new-password' })
    expect(screen.queryByLabelText('New password', { exact: true })).toBeNull()
    expect(screen.queryByLabelText('Confirm new password', { exact: true })).toBeNull()
  })

  it('preserves the existing email/password sign-in flow', async () => {
    render(<AuthGate>Protected app</AuthGate>)
    fireEvent.change(await screen.findByLabelText('Email'), { target: { value: 'owner@example.test' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'existing-password' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }))

    await waitFor(() => {
      expect(authMocks.signInWithPassword).toHaveBeenCalledWith({
        email: 'owner@example.test',
        password: 'existing-password',
      })
    })
  })
})
