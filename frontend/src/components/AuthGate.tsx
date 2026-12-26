import React, { FormEvent, useEffect, useState } from 'react';
import type { Session } from '@supabase/supabase-js';
import {
  authConfigurationError,
  getPasswordRecoveryRedirectUrl,
  hasPasswordRecoveryCallback,
  supabase,
} from '../auth';

interface AuthGateProps {
  children: React.ReactNode;
}

type AuthView = 'sign-in' | 'request-reset' | 'reset-email-sent' | 'update-password' | 'password-updated';

export const AuthGate: React.FC<AuthGateProps> = ({ children }) => {
  const [session, setSession] = useState<Session | null>(null);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [passwordConfirmation, setPasswordConfirmation] = useState('');
  const [view, setView] = useState<AuthView>(
    () => (hasPasswordRecoveryCallback() ? 'update-password' : 'sign-in'),
  );
  const [errorMessage, setErrorMessage] = useState('');
  const [statusMessage, setStatusMessage] = useState('');

  useEffect(() => {
    if (!supabase) {
      return;
    }

    let active = true;
    supabase.auth.getSession().then(({ data, error }) => {
      if (!active) return;
      if (error) {
        setErrorMessage(
          hasPasswordRecoveryCallback()
            ? 'This recovery link may be invalid or expired. Request a new password reset email.'
            : 'Could not restore your sign-in session.',
        );
      }
      setSession(data.session);
      setLoading(false);
    }).catch(() => {
      if (!active) return;
      setErrorMessage('Could not restore your sign-in session.');
      setLoading(false);
    });
    const { data: { subscription } } = supabase.auth.onAuthStateChange((event, nextSession) => {
      setSession(nextSession);
      setErrorMessage('');
      setLoading(false);
      if (event === 'PASSWORD_RECOVERY') setView('update-password');
    });

    return () => {
      active = false;
      subscription.unsubscribe();
    };
  }, []);

  const handleSignIn = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!supabase) return;
    setSubmitting(true);
    setErrorMessage('');
    setStatusMessage('');
    try {
      const { error } = await supabase.auth.signInWithPassword({ email, password });
      if (error) setErrorMessage('Sign-in failed. Check your credentials or contact the project owner.');
    } catch {
      setErrorMessage('Could not reach the authentication service. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const handlePasswordResetRequest = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!supabase) return;
    setSubmitting(true);
    setErrorMessage('');
    setStatusMessage('');
    try {
      const { error } = await supabase.auth.resetPasswordForEmail(email, {
        redirectTo: getPasswordRecoveryRedirectUrl(),
      });
      if (error) {
        setErrorMessage('Unable to send a password reset email. Check the address and try again.');
        return;
      }
      setStatusMessage('If an account exists for that email, a password reset link has been sent.');
      setView('reset-email-sent');
    } catch {
      setErrorMessage('Could not reach the authentication service. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const handlePasswordUpdate = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!supabase) return;
    if (password !== passwordConfirmation) {
      setErrorMessage('The passwords do not match.');
      return;
    }
    setSubmitting(true);
    setErrorMessage('');
    setStatusMessage('');
    try {
      const { error } = await supabase.auth.updateUser({ password });
      if (error) {
        setErrorMessage('Unable to update the password. Ensure it meets the project password requirements and try again.');
        return;
      }
      setPassword('');
      setPasswordConfirmation('');
      setStatusMessage('Your password has been updated.');
      setView('password-updated');
    } catch {
      setErrorMessage('Could not reach the authentication service. Please try again.');
    } finally {
      setSubmitting(false);
    }
  };

  const showError = errorMessage && <p role="alert" className="text-sm text-red-300">{errorMessage}</p>;
  const showStatus = statusMessage && <p role="status" className="text-sm text-emerald-300">{statusMessage}</p>;

  if (authConfigurationError) {
    return (
      <main className="min-h-screen bg-cyber-bg text-cyber-textPrimary grid place-items-center p-6">
        <section className="cyber-card max-w-lg p-6 space-y-3">
          <h1 className="text-lg font-bold text-white">Authentication is not configured</h1>
          <p className="text-sm text-cyber-textSecondary">{authConfigurationError}</p>
        </section>
      </main>
    );
  }

  if (loading) {
    return (
      <main className="min-h-screen bg-cyber-bg text-cyber-textSecondary grid place-items-center">
        Checking secure sign-in session...
      </main>
    );
  }

  if (session && !['update-password', 'password-updated'].includes(view)) return <>{children}</>;

  if (view === 'reset-email-sent' || view === 'password-updated') {
    return (
      <main className="min-h-screen bg-cyber-bg text-cyber-textPrimary grid place-items-center p-6">
        <section className="cyber-card w-full max-w-md p-6 space-y-5">
          <h1 className="text-xl font-bold text-white">NetSentinel AI</h1>
          {showStatus}
          {view === 'reset-email-sent' ? (
            <button
              type="button"
              onClick={() => {
                setErrorMessage('');
                setStatusMessage('');
                setView('sign-in');
              }}
              className="text-sm text-cyber-accentBlue hover:underline"
            >
              Return to sign in
            </button>
          ) : (
            <button
              type="button"
              onClick={() => {
                setErrorMessage('');
                setStatusMessage('');
                setView('sign-in');
              }}
              className="w-full rounded bg-blue-600 px-4 py-2 text-sm font-semibold text-white"
            >
              Continue
            </button>
          )}
        </section>
      </main>
    );
  }

  return (
    <main className="min-h-screen bg-cyber-bg text-cyber-textPrimary grid place-items-center p-6">
      {view === 'update-password' ? (
        <form onSubmit={handlePasswordUpdate} className="cyber-card w-full max-w-md p-6 space-y-5">
          <div>
            <h1 className="text-xl font-bold text-white">Set a new password</h1>
            <p className="mt-1 text-sm text-cyber-textSecondary">Choose a new password for your account.</p>
          </div>
          <label className="block space-y-1 text-xs text-cyber-textSecondary">
            New password
            <input
              type="password"
              autoComplete="new-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="w-full rounded border border-cyber-border bg-cyber-bg px-3 py-2 text-sm text-white"
            />
          </label>
          <label className="block space-y-1 text-xs text-cyber-textSecondary">
            Confirm new password
            <input
              type="password"
              autoComplete="new-password"
              required
              value={passwordConfirmation}
              onChange={(event) => setPasswordConfirmation(event.target.value)}
              className="w-full rounded border border-cyber-border bg-cyber-bg px-3 py-2 text-sm text-white"
            />
          </label>
          {showError}
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded bg-blue-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-60"
          >
            {submitting ? 'Updating password...' : 'Update password'}
          </button>
        </form>
      ) : view === 'request-reset' ? (
        <form onSubmit={handlePasswordResetRequest} className="cyber-card w-full max-w-md p-6 space-y-5">
          <div>
            <h1 className="text-xl font-bold text-white">Reset your password</h1>
            <p className="mt-1 text-sm text-cyber-textSecondary">Enter your account email to request a reset link.</p>
          </div>
          <label className="block space-y-1 text-xs text-cyber-textSecondary">
            Email
            <input
              type="email"
              autoComplete="email"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              className="w-full rounded border border-cyber-border bg-cyber-bg px-3 py-2 text-sm text-white"
            />
          </label>
          {showError}
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded bg-blue-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-60"
          >
            {submitting ? 'Sending...' : 'Send reset link'}
          </button>
          <button
            type="button"
            onClick={() => {
              setErrorMessage('');
              setView('sign-in');
            }}
            className="text-sm text-cyber-accentBlue hover:underline"
          >
            Return to sign in
          </button>
        </form>
      ) : (
        <form onSubmit={handleSignIn} className="cyber-card w-full max-w-md p-6 space-y-5">
          <div>
            <h1 className="text-xl font-bold text-white">NetSentinel AI</h1>
            <p className="mt-1 text-sm text-cyber-textSecondary">Sign in with the authorized project account.</p>
          </div>
          <label className="block space-y-1 text-xs text-cyber-textSecondary">
            Email
            <input
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(event) => setEmail(event.target.value)}
              className="w-full rounded border border-cyber-border bg-cyber-bg px-3 py-2 text-sm text-white"
            />
          </label>
          <label className="block space-y-1 text-xs text-cyber-textSecondary">
            Password
            <input
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              className="w-full rounded border border-cyber-border bg-cyber-bg px-3 py-2 text-sm text-white"
            />
          </label>
          {showError}
          <button
            type="submit"
            disabled={submitting}
            className="w-full rounded bg-blue-600 px-4 py-2 text-sm font-semibold text-white disabled:opacity-60"
          >
            {submitting ? 'Signing in...' : 'Sign in'}
          </button>
          <button
            type="button"
            onClick={() => {
              setErrorMessage('');
              setStatusMessage('');
              setView('request-reset');
            }}
            className="text-sm text-cyber-accentBlue hover:underline"
          >
            Forgot password?
          </button>
          <p className="text-xs text-cyber-textMuted">
            Account registration is disabled. Ask the project owner to provision the authorized account.
          </p>
        </form>
      )}
    </main>
  );
};
