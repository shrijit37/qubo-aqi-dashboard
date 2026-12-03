import { useState } from 'react'
import { useAuth } from '../hooks/useAuth'
import { useOnlineStatus } from '../hooks/useOnlineStatus'

function BrandMark() {
  return (
    <div className="login-mark" aria-hidden="true">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
        <path d="M3 8h11a3 3 0 1 0-3-3" />
        <path d="M3 12h15a3 3 0 1 1-3 3" />
        <path d="M3 16h8" />
      </svg>
    </div>
  )
}

export default function LoginScreen() {
  const { login, sessionDays } = useAuth()
  const online = useOnlineStatus()
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [showPassword, setShowPassword] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const submit = async (event) => {
    event.preventDefault()
    if (busy) return
    setError('')
    setBusy(true)
    try {
      await login(username.trim(), password)
    } catch (caught) {
      if (caught?.name === 'AuthError') {
        setError(caught.message || 'Incorrect username or password.')
      } else if (caught?.status === 429) {
        setError('Too many attempts. Wait a few minutes, then try again.')
      } else {
        setError('Could not reach the dashboard. Check your connection and try again.')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="login-screen">
      <section className="login-card" aria-labelledby="login-title">
        <BrandMark />
        <span className="eyebrow">Qubo Q200</span>
        <h1 id="login-title">Air Quality</h1>
        <p className="login-sub">
          Sign in once. This device stays signed in for {sessionDays || 30} days,
          even after the app is closed or updated.
        </p>

        <form className="login-form" onSubmit={submit}>
          <div className="field">
            <label htmlFor="login-username">Username</label>
            <input
              id="login-username"
              className="input"
              name="username"
              autoComplete="username"
              autoCapitalize="none"
              autoCorrect="off"
              spellCheck="false"
              inputMode="text"
              enterKeyHint="next"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
              disabled={busy}
              required
              autoFocus
            />
          </div>
          <div className="field">
            <label htmlFor="login-password">Password</label>
            <div className="password-field">
              <input
                id="login-password"
                className="input"
                name="password"
                type={showPassword ? 'text' : 'password'}
                autoComplete="current-password"
                enterKeyHint="go"
                value={password}
                onChange={(event) => setPassword(event.target.value)}
                disabled={busy}
                required
              />
              <button
                type="button"
                className="password-toggle"
                onClick={() => setShowPassword((value) => !value)}
                aria-label={showPassword ? 'Hide password' : 'Show password'}
                tabIndex={-1}
              >
                {showPassword ? 'Hide' : 'Show'}
              </button>
            </div>
          </div>

          <div className={`login-message ${error ? 'is-error' : ''}`} aria-live="polite">
            {error || (online ? '' : 'You are offline. Sign-in will work again when the connection returns.')}
          </div>

          <button className="btn primary wide login-submit" type="submit" disabled={busy || !online}>
            {busy ? 'Signing in…' : 'Sign in'}
          </button>
        </form>

        <p className="login-footnote">
          Your readings stay on your own server. Signing out clears the cached copy on this device.
        </p>
      </section>
    </main>
  )
}
