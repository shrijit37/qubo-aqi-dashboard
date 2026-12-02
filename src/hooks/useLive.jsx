import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { getLatest } from '../lib/api'

const LiveContext = createContext(null)

/** One shared EventSource for the whole app, with /api/latest as an immediate seed. */
export function LiveProvider({ children }) {
  const [status, setStatus] = useState(null)
  const [latest, setLatest] = useState(null)
  const [summary, setSummary] = useState(null)
  const [location, setLocation] = useState(null)
  const [outdoorCurrent, setOutdoorCurrent] = useState(null)
  const [outdoorPulse, setOutdoorPulse] = useState(0)
  const listeners = useRef(new Set())

  const absorb = useCallback((data) => {
    if (!data || typeof data !== 'object') return
    const s = data.status && typeof data.status === 'object' ? data.status : data
    if (s && (s.mqtt !== undefined || s.subscribed !== undefined)) {
      setStatus({ ...s })
      const nextLatest = data.latest || s.latest
      const nextSummary = data.summary_24h || s.summary_24h
      const nextPlace = data.location || s.location
      const nextOutdoor = data.outdoor_current || s.outdoor_current
      if (nextLatest) setLatest(nextLatest)
      if (nextSummary) setSummary(nextSummary)
      if (nextPlace) setLocation(nextPlace)
      if (nextOutdoor) setOutdoorCurrent(nextOutdoor)
    }
  }, [])

  useEffect(() => {
    let active = true
    getLatest()
      .then((data) => { if (active) absorb(data) })
      .catch(() => {})

    const es = new EventSource('/api/stream')
    es.onmessage = (ev) => {
      let msg
      try { msg = JSON.parse(ev.data) } catch { return }
      absorb(msg)
      if (msg.type === 'reading' && msg.data) setLatest(msg.data)
      if (msg.type === 'outdoor') setOutdoorPulse((n) => n + 1)
      listeners.current.forEach((fn) => fn(msg))
    }
    return () => { active = false; es.close() }
  }, [absorb])

  const subscribe = useCallback((fn) => {
    listeners.current.add(fn)
    return () => listeners.current.delete(fn)
  }, [])

  const value = useMemo(
    () => ({ status, latest, summary, location, outdoorCurrent, outdoorPulse, subscribe }),
    [status, latest, summary, location, outdoorCurrent, outdoorPulse, subscribe]
  )

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>
}

export function useLive() {
  const ctx = useContext(LiveContext)
  if (!ctx) throw new Error('useLive must be used inside LiveProvider')
  return ctx
}
