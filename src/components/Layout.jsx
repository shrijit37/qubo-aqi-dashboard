import { useEffect, useRef, useState } from 'react'
import { Link, NavLink, useLocation } from 'react-router-dom'
import AtmosphericDither from './AtmosphericDither'
import OfflineBanner from './OfflineBanner'
import { useAuth } from '../hooks/useAuth'
import { useLive } from '../hooks/useLive'
import { useStandalone } from '../hooks/useStandalone'
import { band, category, isLive, statusText } from '../lib/format'

function Brand() {
  return (
    <Link to="/" className="brand" aria-label="Air Quality dashboard">
      <div className="mark">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
          <path d="M3 8h11a3 3 0 1 0-3-3" />
          <path d="M3 12h15a3 3 0 1 1-3 3" />
          <path d="M3 16h8" />
        </svg>
      </div>
      <div className="brand-copy">
        <h1>Air Quality</h1>
        <div className="sub">Qubo Smart Air Purifier Q200</div>
      </div>
    </Link>
  )
}

function DashboardIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 13a8 8 0 0 1 16 0" />
      <path d="M12 13v6" />
      <path d="M8.5 19h7" />
    </svg>
  )
}

function InsightsIcon() {
  return (
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 19V9m5 10V5m5 14v-7m5 7V8" />
      <path d="M2 21h20" />
    </svg>
  )
}

export default function Layout({ children }) {
  const { status, latest, connection } = useLive()
  const { user, logout } = useAuth()
  const standalone = useStandalone()
  const location = useLocation()
  const [installEvent, setInstallEvent] = useState(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [logoutBusy, setLogoutBusy] = useState(false)
  const [logoutError, setLogoutError] = useState('')
  const menuRef = useRef(null)
  const pm = latest?.pm25 ?? null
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

  useEffect(() => {
    setMenuOpen(false)
    window.scrollTo(0, 0)
  }, [location.pathname])

  useEffect(() => {
    if (!menuOpen) return undefined
    const close = (event) => {
      if (menuRef.current && !menuRef.current.contains(event.target)) setMenuOpen(false)
    }
    const onKey = (event) => { if (event.key === 'Escape') setMenuOpen(false) }
    document.addEventListener('pointerdown', close)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', close)
      document.removeEventListener('keydown', onKey)
    }
  }, [menuOpen])

  const liveText = connection === 'offline'
    ? 'Offline'
    : connection === 'reconnecting'
      ? 'Reconnecting…'
      : statusText(status)
  const dotClass = connection === 'offline'
    ? 'off'
    : isLive(status)
      ? 'on'
      : status?.mqtt === 'reconnecting' || connection === 'reconnecting' ? '' : 'off'

  const install = async () => {
    if (!installEvent) return
    setMenuOpen(false)
    await installEvent.prompt()
    await installEvent.userChoice
    setInstallEvent(null)
  }

  const signOut = async () => {
    if (logoutBusy) return
    setLogoutError('')
    setLogoutBusy(true)
    try {
      await logout()
      setMenuOpen(false)
    } catch (error) {
      setLogoutError(
        error?.message || 'Could not sign out. Check your connection and try again.',
      )
      setMenuOpen(true)
    } finally {
      setLogoutBusy(false)
    }
  }

  return (
    <div className={`app-shell${standalone ? ' is-standalone' : ''}`}>
      <div className={`bg-layer band-${band(pm)}`} aria-hidden="true">
        <AtmosphericDither />
        <div
          className="bg-glow"
          style={{ background: `radial-gradient(760px 420px at 10% -5%, ${airColor}26, transparent 72%)` }}
        />
        <div className="bg-veil" />
      </div>

      <div className="wrap">
        <header className="topbar">
          <Brand />
          <div className="topbar-right">
            <nav className="nav nav-desktop" aria-label="Primary">
              <NavLink to="/" end className={({ isActive }) => (isActive ? 'active' : '')}>Dashboard</NavLink>
              <NavLink to="/insights" className={({ isActive }) => (isActive ? 'active' : '')}>Insights</NavLink>
            </nav>
            <div className="live" role="status" aria-live="polite">
              <span className={`dot ${dotClass}`} />
              <span>{liveText}</span>
            </div>
            <div className="profile" ref={menuRef}>
              <button
                type="button"
                className="avatar"
                aria-label="Account menu"
                aria-expanded={menuOpen}
                onClick={() => {
                  setLogoutError('')
                  setMenuOpen((value) => !value)
                }}
              >
                {(user || 'A').slice(0, 1).toUpperCase()}
              </button>
              {menuOpen && (
                <div className="user-menu" role="menu">
                  <div className="user-menu__head">
                    <span>Signed in as</span>
                    <b>{user || 'this device'}</b>
                  </div>
                  {installEvent && !standalone && (
                    <button type="button" role="menuitem" onClick={install}>
                      Install app
                    </button>
                  )}
                  {logoutError && (
                    <div className="user-menu__error" role="alert">{logoutError}</div>
                  )}
                  <button
                    type="button"
                    role="menuitem"
                    className="user-menu__danger"
                    onClick={signOut}
                    disabled={logoutBusy}
                  >
                    {logoutBusy ? 'Signing out…' : 'Sign out'}
                  </button>
                </div>
              )}
            </div>
          </div>
        </header>

        <OfflineBanner />

        <main className="app-main" key={location.pathname}>
          {children}
        </main>

        <footer className="site-footer">
          Live over MQTT · stored in SQLite · works offline as an installed app
        </footer>
      </div>

      <nav className="tabbar" aria-label="Primary">
        <NavLink to="/" end className={({ isActive }) => (isActive ? 'active' : '')}>
          <DashboardIcon />
          <span>Dashboard</span>
        </NavLink>
        <NavLink to="/insights" className={({ isActive }) => (isActive ? 'active' : '')}>
          <InsightsIcon />
          <span>Insights</span>
        </NavLink>
      </nav>
    </div>
  )
}
