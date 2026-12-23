import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { getAuthStatus, getLatest, notifySessionExpired, onUnauthorized } from '../lib/api'
import { readCachedValue, writeCache } from '../lib/cache'
import { setLiveReactivator } from '../lib/liveActivation'

const LiveContext = createContext(null)
const SNAPSHOT_KEY = 'snapshot'
// Beyond this age a "latest" reading is old news, not a live feed.
const STALE_READING_MS = 3 * 60 * 1000

/** Timestamp of the actual reading in a payload, for honest "cached" ages. */
function readingTime(data) {
  const recorded = data?.latest?.recorded_at || data?.data?.recorded_at
  if (!recorded) return null
  const ms = new Date(recorded).getTime()
  return Number.isFinite(ms) ? ms : null
}

/** One shared EventSource for the whole app, with a cached snapshot for offline starts. */
export function LiveProvider({ children }) {
  const cached = useRef(readCachedValue(SNAPSHOT_KEY))
  const [status, setStatus] = useState(cached.current?.status || null)
  const [latest, setLatest] = useState(cached.current?.latest || null)
  const [summary, setSummary] = useState(cached.current?.summary || null)
  const [location, setLocation] = useState(cached.current?.location || null)
  const [outdoorCurrent, setOutdoorCurrent] = useState(cached.current?.outdoorCurrent || null)
  const [outdoorWind, setOutdoorWind] = useState(cached.current?.outdoorWind || null)
  const [forecast, setForecast] = useState(cached.current?.forecast || null)
  const [outdoorPulse, setOutdoorPulse] = useState(0)
  const [connection, setConnection] = useState(
    () => (typeof navigator !== 'undefined' && navigator.onLine ? 'connecting' : 'offline'),
  )
  const [lastUpdated, setLastUpdated] = useState(cached.current?.readingAt || null)
  const [reconnectKey, setReconnectKey] = useState(0)
  const listeners = useRef(new Set())
  const snapshot = useRef({ ...(cached.current || {}) })
  // False after unmount (for example when signing out). Late responses must
  // never repopulate the offline cache that sign-out just cleared.
  const active = useRef(true)

  const commit = useCallback((patch, readingAt = null) => {
    if (!active.current) return
    snapshot.current = {
      ...snapshot.current,
      ...patch,
      savedAt: Date.now(),
      // Keep the last real reading's time across status-only messages so the
      // offline banner never claims a fresh reading that never arrived.
      readingAt: readingAt || snapshot.current.readingAt || null,
    }
    writeCache(SNAPSHOT_KEY, snapshot.current)
    setLastUpdated(snapshot.current.readingAt)
  }, [])

  const absorb = useCallback((data) => {
    if (!data || typeof data !== 'object') return
    // Terminal session events are handled by the stream listener, never here:
    // absorbing one would mark an already-dead session as live.
    if (data.type === 'session_expired') return
    const source = data.status && typeof data.status === 'object' ? data.status : data
    const patch = {}

    if (source && (source.mqtt !== undefined || source.subscribed !== undefined)) {
      setStatus({ ...source })
      patch.status = { ...source }
      const nextLatest = data.latest || source.latest
      const nextSummary = data.summary_24h || source.summary_24h
      const nextPlace = data.location || source.location
      const nextOutdoor = data.outdoor_current || source.outdoor_current
      const hasWind = 'outdoor_wind' in data || 'outdoor_wind' in source
      const nextWind = data.outdoor_wind !== undefined ? data.outdoor_wind : source.outdoor_wind
      // An explicit null (location change, unavailable snapshot) must clear
      // the cached forecast, not fall through to the previous value.
      const nextForecast = 'forecast' in data ? data.forecast : source.forecast
      if (nextLatest) { setLatest(nextLatest); patch.latest = nextLatest }
      if (nextSummary) { setSummary(nextSummary); patch.summary = nextSummary }
      if (nextPlace) { setLocation(nextPlace); patch.location = nextPlace }
      if (nextOutdoor) { setOutdoorCurrent(nextOutdoor); patch.outdoorCurrent = nextOutdoor }
      if (hasWind) {
        setOutdoorWind(nextWind ?? null)
        patch.outdoorWind = nextWind ?? null
      }
      if (nextForecast !== undefined) { setForecast(nextForecast); patch.forecast = nextForecast }
    }

    // Only a real reading event (or the initial /api/latest fetch) is a new
    // sample. A `state` poll re-sends the *same* row with a fresh status, so it
    // must not refresh the reading timestamp or change connection freshness.
    const isReading = data.type === 'reading' || data.type === 'snapshot'
      || (!data.type && Boolean(data.latest))
    if (isReading && data.data) {
      setLatest(data.data)
      patch.latest = data.data
    }
    if (data.type === 'outdoor') setOutdoorPulse((value) => value + 1)
    // A location change explicitly invalidates the forecast; allow a null
    // payload here so the card cannot keep showing the previous place's trend.
    if (data.type === 'forecast') {
      setForecast(data.forecast)
      patch.forecast = data.forecast
    }

    if (Object.keys(patch).length) {
      const stamp = isReading ? readingTime(data) : null
      if (isReading && stamp != null) {
        const fresh = Date.now() - stamp <= STALE_READING_MS
        // A buffered SSE frame or a late fetch must not claim a live
        // connection while the device is offline.
        const online = typeof navigator === 'undefined' || navigator.onLine
        setConnection((current) => (
          fresh && online ? 'live' : current === 'live' ? 'reconnecting' : current
        ))
      }
      commit(patch, stamp)
    }
    listeners.current.forEach((listener) => {
      try { listener(data) } catch { /* a listener must not break the stream */ }
    })
  }, [commit])

  // A quiet stream is not a live reading. Age the cached data on a timer too,
  // so the badges and top bar stop claiming Live even if no SSE packet arrives.
  useEffect(() => {
    const timer = setInterval(() => {
      if (!lastUpdated || Date.now() - lastUpdated > STALE_READING_MS) {
        setConnection((current) => (current === 'live' ? 'reconnecting' : current))
      }
    }, 15_000)
    return () => clearInterval(timer)
  }, [lastUpdated])

  useEffect(() => {
    const stop = onUnauthorized(() => {
      // Sign-out clears the cache first; deactivate immediately so an SSE
      // message arriving before AuthGate unmounts cannot re-persist readings.
      active.current = false
    })
    return stop
  }, [])

  useEffect(() => {
    active.current = true
    const controller = new AbortController()
    getLatest(controller.signal)
      .then((data) => {
        if (active.current) absorb(data)
      })
      .catch(() => {})

    setConnection(navigator.onLine ? 'connecting' : 'offline')
    const stream = new EventSource('/api/stream')
    // Opening the transport is not fresh data; wait for a reading (or the
    // initial /api/latest fetch) before hiding the cached-data markers.
    stream.onopen = () => setConnection((current) => (
      current === 'offline' || current === 'reconnecting' || current === 'live'
        ? current
        : 'connecting'
    ))
    stream.onmessage = (event) => {
      let message
      try { message = JSON.parse(event.data) } catch { return }
      if (message?.type === 'session_expired') {
        // The server closed this stream after sign-out/expiry. Route it to the
        // auth layer so AuthGate shows the login screen instead of stale data.
        stream.close()
        notifySessionExpired()
        return
      }
      absorb(message)
    }
    stream.onerror = () => {
      setConnection(navigator.onLine ? 'reconnecting' : 'offline')
      // EventSource does not expose the HTTP status of a failed handshake. A
      // 401 from auth_middleware stops retries forever, so check the session
      // explicitly: a genuine expiry/revocation must reach the login screen
      // instead of leaving cached readings under a reconnecting banner.
      if (navigator.onLine) {
        getAuthStatus()
          .then((data) => { if (data && data.authenticated === false) notifySessionExpired() })
          .catch(() => { /* network failure: keep the last known session */ })
      }
    }
    return () => {
      active.current = false
      controller.abort()
      stream.close()
    }
  }, [absorb, reconnectKey])

  useEffect(() => {
    const onOnline = () => setReconnectKey((value) => value + 1)
    const onOffline = () => setConnection('offline')
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [])

  const reconnect = useCallback(() => {
    setConnection(navigator.onLine ? 'connecting' : 'offline')
    setReconnectKey((value) => value + 1)
  }, [])

  const subscribe = useCallback((listener) => {
    listeners.current.add(listener)
    return () => listeners.current.delete(listener)
  }, [])

  // A 401 deactivates the cache and can close the stream. Signing back in
  // must re-enable writes *and* reopen /api/stream + /api/latest, otherwise
  // the restored UI keeps showing data from a revoked session's transport.
  useEffect(() => {
    setLiveReactivator(() => {
      active.current = true
      setReconnectKey((value) => value + 1)
    })
    return () => setLiveReactivator(null)
  }, [])

  const value = useMemo(
    () => ({
      status,
      latest,
      summary,
      location,
      outdoorCurrent,
      outdoorWind,
      forecast,
      outdoorPulse,
      connection,
      lastUpdated,
      reconnect,
      subscribe,
    }),
    [
      status,
      latest,
      summary,
      location,
      outdoorCurrent,
      outdoorWind,
      forecast,
      outdoorPulse,
      connection,
      lastUpdated,
      reconnect,
      subscribe,
    ],
  )

  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>
}

export function useLive() {
  const context = useContext(LiveContext)
  if (!context) throw new Error('useLive must be used inside LiveProvider')
  return context
}
