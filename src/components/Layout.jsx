import { useEffect, useState } from 'react'
import { Link, NavLink } from 'react-router-dom'
import AtmosphericDither from './AtmosphericDither'
import { useLive } from '../hooks/useLive'
import { band, category, isLive, statusText } from '../lib/format'

function Brand() {
  return (
    <Link to="/" className="brand">
      <div className="mark">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
          <path d="M3 8h11a3 3 0 1 0-3-3" />
          <path d="M3 12h15a3 3 0 1 1-3 3" />
          <path d="M3 16h8" />
        </svg>
      </div>
      <div>
        <h1>Air Quality</h1>
        <div className="sub">Qubo Smart Air Purifier Q200 · live monitor</div>
      </div>
    </Link>
  )
}

export default function Layout({ children }) {
  const { status, latest } = useLive()
  const [installEvent, setInstallEvent] = useState(null)
  const pm = latest?.pm25 ?? null
  const airBand = band(pm)
  const airColor = category(pm).color

  useEffect(() => {
    const onPrompt = (event) => { event.preventDefault(); setInstallEvent(event) }
    const onInstalled = () => setInstallEvent(null)
    window.addEventListener('beforeinstallprompt', onPrompt)
    window.addEventListener('appinstalled', onInstalled)
    return () => {
      window.removeEventListener('beforeinstallprompt', onPrompt)
      window.removeEventListener('appinstalled', onInstalled)
    }
  }, [])

  const dotClass = isLive(status) ? 'on' : status?.mqtt === 'reconnecting' ? '' : 'off'

  return (
    <div className="app-shell">
      <div className={`bg-layer band-${airBand}`} aria-hidden="true">
        <AtmosphericDither />
        <div className="bg-glow" style={{ background: `radial-gradient(760px 420px at 10% -5%, ${airColor}26, transparent 72%)` }} />
        <div className="bg-veil" />
      </div>

      <div className="wrap">
        <header className="topbar">
          <Brand />
          <div className="topbar-right">
            <nav className="nav">
              <NavLink to="/" end className={({ isActive }) => (isActive ? 'active' : '')}>Dashboard</NavLink>
              <NavLink to="/insights" className={({ isActive }) => (isActive ? 'active' : '')}>Insights</NavLink>
            </nav>
            <div className="live">
              <span className={`dot ${dotClass}`} />
              <span>{statusText(status)}</span>
            </div>
            {installEvent && (
              <button
                className="btn install-btn"
                onClick={async () => {
                  await installEvent.prompt()
                  await installEvent.userChoice
                  setInstallEvent(null)
                }}
              >
                Install app
              </button>
            )}
          </div>
        </header>

        <main>{children}</main>

        <footer className="site-footer">
          Live over MQTT · stored in SQLite · works offline as an installed app
        </footer>
      </div>
    </div>
  )
}
