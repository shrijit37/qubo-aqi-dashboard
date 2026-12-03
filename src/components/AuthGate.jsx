import { useAuth } from '../hooks/useAuth'
import LoginScreen from './LoginScreen'

function SplashScreen() {
  return (
    <main className="splash-screen" aria-label="Loading Air Quality">
      <div className="splash-mark" aria-hidden="true">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
          <path d="M3 8h11a3 3 0 1 0-3-3" />
          <path d="M3 12h15a3 3 0 1 1-3 3" />
          <path d="M3 16h8" />
        </svg>
      </div>
      <div className="splash-bar" aria-hidden="true"><span /></div>
      <p>Opening Air Quality…</p>
    </main>
  )
}

export default function AuthGate({ children }) {
  const auth = useAuth()
  if (auth.loading) return <SplashScreen />
  if (auth.authEnabled && !auth.authenticated) return <LoginScreen />
  return children
}
