import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getHistory, getLatest } from '../lib/api'
import { ageLabel, category, dateTimeLabel, timeLabel } from '../lib/format'
import { readCachedValue, writeCache } from '../lib/cache'
import { useLive } from '../hooks/useLive'
import { useNow } from '../hooks/useNow'
import LineChart from '../components/LineChart'
import StatBento from '../components/StatBento'
import AqiCrystalBall from '../components/AqiCrystalBall'
import ForecastCard from '../components/ForecastCard'
import { Link } from 'react-router-dom'

const HOURS = [1, 6, 24]
const MAX_CACHED_ROWS = 2000

const Icon = ({ children }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    {children}
  </svg>
)

export default function Dashboard() {
  const {
    status, latest: liveLatest, summary: liveSummary, outdoorCurrent, outdoorWind,
    connection, lastUpdated, subscribe,
  } = useLive()
  const now = useNow()
  // A cold first load has no reading yet, so it must not claim to be showing
  // cached data. Only stale *existing* readings get the cached marker.
  const cached = connection !== 'live' && Boolean(lastUpdated)
  const [history, setHistory] = useState([])
  const [windowHours, setWindowHours] = useState(6)
  const [localLatest, setLocalLatest] = useState(null)
  const [localSummary, setLocalSummary] = useState(null)
  const [, forceTick] = useState(0)
  const mounted = useRef(true)
  const cachePayload = useRef(null)
  // The key whose rows are actually in `history`. Until a fetch (or cached
  // fallback) for the selected window completes, do not persist old rows under
  // the new key.
  const [loadedKey, setLoadedKey] = useState(null)

  const cacheKey = `history:${windowHours}`

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const load = useCallback(async () => {
    try {
      const [latest, hist] = await Promise.all([getLatest(), getHistory(windowHours)])
      if (!mounted.current) return
      if (latest.latest) setLocalLatest(latest.latest)
      if (latest.summary_24h) setLocalSummary(latest.summary_24h)
      setHistory(hist.readings || [])
      setLoadedKey(cacheKey)
    } catch (error) {
      if (!mounted.current) return
      console.warn('poll failed', error)
      const cached = readCachedValue(cacheKey)
      if (cached) {
        if (cached.latest) setLocalLatest(cached.latest)
        if (cached.summary) setLocalSummary(cached.summary)
        if (Array.isArray(cached.readings)) setHistory(cached.readings)
        setLoadedKey(cacheKey)
      } else {
        // No rows for the selected window: never show the previous window's
        // data under a new tab, and never persist it under the new key.
        setHistory([])
        setLoadedKey(null)
      }
    }
  }, [windowHours, cacheKey])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    const timer = setInterval(load, 60_000)
    return () => clearInterval(timer)
  }, [load])

  // Keep the last successful window on disk so a cold offline launch is useful.
  // Writes are debounced and capped: SSE updates arrive every minute, and the
  // 168h window can otherwise stringify thousands of rows on each reading.
  useEffect(() => {
    cachePayload.current = {
      cacheKey,
      readings: history,
      latest: localLatest,
      summary: localSummary,
    }
  }, [cacheKey, history, localLatest, localSummary])

  const persistHistory = useCallback(() => {
    const payload = cachePayload.current
    if (
      !mounted.current || !payload || !payload.readings.length
      || payload.cacheKey !== loadedKey
    ) return
    writeCache(payload.cacheKey, {
      readings: payload.readings.slice(-MAX_CACHED_ROWS),
      latest: payload.latest,
      summary: payload.summary,
    })
  }, [loadedKey])

  useEffect(() => {
    if (!history.length || loadedKey !== cacheKey) return undefined
    const timer = setTimeout(persistHistory, 2000)
    return () => clearTimeout(timer)
  }, [history, localLatest, localSummary, cacheKey, loadedKey, persistHistory])

  useEffect(() => {
    window.addEventListener('pagehide', persistHistory)
    return () => window.removeEventListener('pagehide', persistHistory)
  }, [persistHistory])

  useEffect(() => subscribe((msg) => {
    if (msg.type === 'reading' && msg.data) {
      setHistory((prev) => {
        const index = prev.findIndex((r) => r.minute === msg.data.minute)
        if (index >= 0) {
          const next = [...prev]
          next[index] = msg.data
          return next
        }
        return [...prev, msg.data]
      })
    } else if (msg.type === 'snapshot') {
      load()
    }
  }), [subscribe, load])

  // Keep the chart window aligned with the clock as time passes.
  useEffect(() => {
    const timer = setInterval(() => forceTick((n) => n + 1), 30_000)
    return () => clearInterval(timer)
  }, [])

  const latest = liveLatest || localLatest
  const sum = liveSummary || localSummary
  const cat = category(latest?.pm25 ?? null)
  const pm = latest?.pm25
  const pct = pm == null ? 0 : Math.min(100, (pm / 250) * 100)

  const chart = useMemo(() => {
    const cutoff = Date.now() - windowHours * 3600 * 1000
    const rows = history.filter((r) => r.minute * 1000 >= cutoff)
    const t0 = rows.length ? rows[0].minute * 1000 : cutoff
    const t1 = rows.length ? rows[rows.length - 1].minute * 1000 : Date.now()
    const yMax = Math.ceil(Math.max(100, ...rows.map((r) => r.pm25)) / 50) * 50
    return {
      t0, t1, yMax,
      series: [{
        name: 'PM2.5',
        color: cat.color,
        fill: true,
        data: rows.map((r) => ({ t: r.minute * 1000, v: r.pm25 })),
      }],
    }
  }, [history, windowHours, cat.color])

  const chips = []
  if (latest) {
    if (latest.is_on != null) chips.push(['Power', latest.is_on ? 'On' : 'Off', latest.is_on])
    if (latest.fan_speed != null) chips.push(['Fan speed', latest.fan_speed])
    if (latest.mode) chips.push(['Mode', latest.mode])
    if (latest.child_lock != null) chips.push(['Child lock', latest.child_lock ? 'On' : 'Off'])
    if (latest.filter_life != null) chips.push(['Filter life', `${latest.filter_life}%`])
  }

  const stats = [
    {
      label: 'Average · 24h', colSpan: 2, rowSpan: 2, color: cat.color,
      icon: <Icon><path d="M4 18V9m6 9V5m6 13v-7m4 7H2" /></Icon>,
      value: sum?.avg_pm25 != null ? Math.round(sum.avg_pm25) : '—',
      unit: sum?.avg_pm25 != null ? 'µg/m³' : undefined,
      note: `${sum?.total ?? 0} one-minute samples`,
      spark: history.slice(-40).map((r) => r.pm25),
    },
    {
      label: 'Lowest · 24h',
      icon: <Icon><path d="M12 4v16m0 0-5-5m5 5 5-5" /></Icon>,
      value: sum?.min_pm25 ?? '—',
      unit: sum?.min_pm25 != null ? 'µg/m³' : undefined,
    },
    {
      label: 'Highest · 24h',
      icon: <Icon><path d="M12 20V4m0 0-5 5m5-5 5 5" /></Icon>,
      value: sum?.max_pm25 ?? '—',
      unit: sum?.max_pm25 != null ? 'µg/m³' : undefined,
    },
    {
      label: 'Readings · 24h', colSpan: 2,
      icon: <Icon><><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></></Icon>,
      value: sum?.total ?? '—',
      note: 'saved once per minute',
    },
    {
      label: 'Device status', colSpan: 4, compact: true,
      icon: <Icon><><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M7 9h.01M11 9h.01M15 9h.01" /></></Icon>,
      value: latest ? (latest.is_on ? 'Running' : 'Standby') : '—',
      extra: chips.length
        ? chips.map(([key, value, on]) => (
          <span className="chip" key={key}>
            {on !== undefined && <i style={on ? undefined : { background: '#f59e0b' }} />}
            {key} <b>{value}</b>
          </span>
        ))
        : <span className="chip">Waiting for device data…</span>,
    },
  ]

  return (
    <div style={{ '--series': cat.color }}>
      <section className="hero-stage" aria-label="Live air quality">
        <div
          className="hero-stage__halo"
          aria-hidden="true"
          style={{ background: `radial-gradient(circle, ${cat.color}, transparent 68%)` }}
        />
        <div className="hero-stage__head">
          <span className="eyebrow">{cached ? 'Indoor air quality' : 'Live indoor air quality'}</span>
          <span className="badge" style={{ color: cat.color, background: cat.bg }}>{cat.label}</span>
          {cached && (
            <span className="cached-badge" title="Saved readings; the next successful connection refreshes them automatically.">
              Cached · not live{lastUpdated ? ` · ${ageLabel(lastUpdated, now)}` : ''}
            </span>
          )}
        </div>
        <AqiCrystalBall
          size={0.7}
          indoorPm25={pm}
          outdoorPm25={outdoorCurrent?.pm25 ?? null}
          outdoorAqi={outdoorCurrent?.us_aqi ?? null}
          outdoorWind={outdoorWind}
        />
        <p className="hero-stage__note">{cat.note}</p>
        <div className="hero-stage__scale">
          <div className="scale-head">
            <span>
              {cached && lastUpdated
                ? `Cached reading from ${timeLabel(lastUpdated)} · ${ageLabel(lastUpdated, now)}`
                : latest ? `Updated ${timeLabel(new Date(latest.recorded_at).getTime())}` : 'Waiting for data'}
            </span>
            <span>Inner orb indoor · outer ring outdoor</span>
          </div>
          <div className="scale-track"><div className="marker" style={{ left: `${pct}%` }} /></div>
          <div className="scale-labels">
            <span>0</span><span>50</span><span>100</span><span>150</span><span>200+</span>
          </div>
        </div>
      </section>

      <ForecastCard />

      <StatBento stats={stats} columns={4} rowHeight={104} glowColor={cat.color} />

      <section className="card chart-card">
        <div className="chart-head">
          <div>
            <h2 className="chart-title">PM2.5 history</h2>
            <div className="chart-sub">
              Saved every minute · hover for details{cached ? ' · showing cached data' : ''}
            </div>
          </div>
          <div className="tabs">
            {HOURS.map((h) => (
              <button
                key={h}
                className={`tab ${windowHours === h ? 'active' : ''}`}
                onClick={() => setWindowHours(h)}
              >
                {h}h
              </button>
            ))}
          </div>
        </div>
        {chart.series[0].data.length ? (
          <LineChart
            key={windowHours}
            series={chart.series}
            domain={[chart.t0, chart.t1]}
            yMax={chart.yMax}
            gradientId="dashboardFade"
            ariaLabel="PM2.5 history"
            tooltip={(hover) => {
              const p = hover.bySeries['PM2.5']
              if (!p) return null
              return <><b>{Math.round(p.v)} µg/m³</b><br />{dateTimeLabel(p.t)}</>
            }}
          />
        ) : (
          <div className="empty">No readings in this window yet — collecting…</div>
        )}
      </section>

      <div className="dashboard-footer">
        Last source: <b>{latest?.source || '—'}</b> · <Link to="/insights">Open full insights →</Link>
      </div>
      <div className="sr-only" aria-live="polite">{status?.mqtt || ''}</div>
    </div>
  )
}
