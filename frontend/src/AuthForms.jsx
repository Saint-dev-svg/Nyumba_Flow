import { useState } from 'react'
import { apiRequest } from './api/client.js'

export function RegisterForm({ onRegistered }) {
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(event) {
    event.preventDefault()
    setError('')
    if (!fullName.trim()) return setError('Enter your full name.')
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) return setError('Enter a valid email address.')
    if (password.length < 12) return setError('Password must be at least 12 characters.')
    setBusy(true)
    try {
      await apiRequest('/api/auth/register', {
        method: 'POST',
        body: { full_name: fullName.trim(), email: email.trim(), password },
      })
      await onRegistered(email.trim(), password)
    } catch (err) {
      setError(err.message || 'Unable to create your account.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={submit} noValidate aria-labelledby="register-heading">
      <h2 id="register-heading">Create your landlord account</h2>
      {error && <div className="form-error" role="alert">{error}</div>}
      <div className="field-group">
        <label htmlFor="register-name">Full name</label>
        <input id="register-name" autoComplete="name" value={fullName} disabled={busy}
          onChange={(e) => setFullName(e.target.value)} required />
      </div>
      <div className="field-group">
        <label htmlFor="register-email">Email address</label>
        <input id="register-email" type="email" autoComplete="username" value={email} disabled={busy}
          onChange={(e) => setEmail(e.target.value)} required />
      </div>
      <div className="field-group">
        <label htmlFor="register-password">Password (at least 12 characters)</label>
        <input id="register-password" type="password" autoComplete="new-password" value={password}
          disabled={busy} onChange={(e) => setPassword(e.target.value)} required />
      </div>
      <button className="primary-button" type="submit" disabled={busy}>
        {busy ? 'Creating…' : 'Create account'}
      </button>
    </form>
  )
}

export function PasswordResetForm() {
  const [email, setEmail] = useState('')
  const [token, setToken] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [busy, setBusy] = useState(false)

  async function requestReset(event) {
    event.preventDefault()
    setError('')
    setBusy(true)
    try {
      const result = await apiRequest('/api/auth/password-reset/request', {
        method: 'POST', body: { email: email.trim() },
      })
      setMessage(result?.message || 'If that email has an account, a reset link has been sent.')
    } catch (err) {
      setError(err.message || 'Unable to request a password reset.')
    } finally {
      setBusy(false)
    }
  }

  async function confirmReset(event) {
    event.preventDefault()
    setError('')
    if (password.length < 12) return setError('Password must be at least 12 characters.')
    setBusy(true)
    try {
      await apiRequest('/api/auth/password-reset/confirm', {
        method: 'POST', body: { token: token.trim(), password },
      })
      setMessage('Password updated. You can now sign in with your new password.')
      setToken('')
      setPassword('')
    } catch (err) {
      setError(err.message || 'Unable to reset your password.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <h2 id="reset-heading">Reset your password</h2>
      {error && <div className="form-error" role="alert">{error}</div>}
      {message && <div className="form-note" role="status">{message}</div>}
      <form onSubmit={requestReset} noValidate aria-labelledby="reset-heading">
        <div className="field-group">
          <label htmlFor="reset-email">Email address</label>
          <input id="reset-email" type="email" autoComplete="username" value={email} disabled={busy}
            onChange={(e) => setEmail(e.target.value)} required />
        </div>
        <button className="primary-button" type="submit" disabled={busy || !email.trim()}>
          {busy ? 'Sending…' : 'Email me a reset link'}
        </button>
      </form>
      <form onSubmit={confirmReset} noValidate aria-label="Confirm password reset">
        <div className="field-group">
          <label htmlFor="reset-token">Reset token from your email</label>
          <input id="reset-token" value={token} disabled={busy}
            onChange={(e) => setToken(e.target.value)} required />
        </div>
        <div className="field-group">
          <label htmlFor="reset-password">New password (at least 12 characters)</label>
          <input id="reset-password" type="password" autoComplete="new-password" value={password}
            disabled={busy} onChange={(e) => setPassword(e.target.value)} required />
        </div>
        <button className="primary-button" type="submit" disabled={busy || !token.trim()}>
          {busy ? 'Resetting…' : 'Set new password'}
        </button>
      </form>
    </div>
  )
}
