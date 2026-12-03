import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getHistoryFull, getInsights, getLatest, getOutdoor } from '../lib/api'
import { ageLabel, category, dateTimeLabel, fmtNum, heatColor, localHour, timeLabel } from '../lib/format'
import { readCachedValue, writeCache } from '../lib/cache'
import { useLive } from '../hooks/useLive'
import { useNow } from '../hooks/useNow'
import { useOnlineStatus } from '../hooks/useOnlineStatus'
import LineChart from '../components/LineChart'
import LocationModal from '../components/LocationModal'
import StatBento from '../components/StatBento'

const INSIGHTS_CACHE = 'insights'
// Keep the full 7-day window fetched by getHistoryFull() (one reading per
// minute ≈ 10,080 rows) so the offline heat map still covers every hour it
// claims to, and "Cleanest hour" is computed from the same window.
const MAX_CACHED_ROWS = 10_000

const HOURS = [6, 24, 168]

const Icon = ({ children }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    {children}
  </svg>
)

export default function Insights() {
  const {
    latest: liveLatest, location: livePlace, outdoorCurrent: liveOutdoor,
    outdoorPulse, connection, lastUpdated, subscribe,
  } = useLive()
  const online = useOnlineStatus()
  const now = useNow()
  // A cold first load has no saved reading, so it must not claim to show one.
  const cached = connection !== 'live' && Boolean(lastUpdated)
  const [insights, setInsights] = useState({})
  const [outdoor, setOutdoor] = useState(null)
  const [indoorRows, setIndoorRows] = useState([])
  const [outdoorRows, setOutdoorRows] = useState([])
  const [windowHours, setWindowHours] = useState(24)
  const [modalOpen, setModalOpen] = useState(false)
  const [localLatest, setLocalLatest] = useState(null)
  const [, forceTick] = useState(0)
  const mounted = useRef(true)

  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])

  const loadAll = useCallback(async () => {
    try {
      const [ins, out, hist, latest] = await Promise.all([
        getInsights(), getOutdoor(168), getHistoryFull(), getLatest(),
      ])
      if (!mounted.current) return
      setInsights(ins)
      setOutdoor(out)
      setIndoorRows(hist.readings || [])
      setOutdoorRows(out.rows || [])
      if (latest.latest) setLocalLatest(latest.latest)
      writeCache(INSIGHTS_CACHE, {
        insights: ins,
        outdoor: out,
        indoorRows: (hist.readings || []).slice(-MAX_CACHED_ROWS),
        outdoorRows: (out.rows || []).slice(-MAX_CACHED_ROWS),
        latest: latest.latest || null,
      })
    } catch (error) {
      if (!mounted.current) return
      console.warn('load failed', error)
      const cached = readCachedValue(INSIGHTS_CACHE)
      if (cached) {
        if (cached.insights) setInsights(cached.insights)
        if (cached.outdoor) setOutdoor(cached.outdoor)
        if (Array.isArray(cached.indoorRows)) setIndoorRows(cached.indoorRows)
        if (Array.isArray(cached.outdoorRows)) setOutdoorRows(cached.outdoorRows)
        if (cached.latest) setLocalLatest(cached.latest)
      }
    }
  }, [])

  useEffect(() => { loadAll() }, [loadAll])
  useEffect(() => {
    const timer = setInterval(loadAll, 60_000)
    return () => clearInterval(timer)
  }, [loadAll])
  useEffect(() => {
    if (outdoorPulse > 0) loadAll()
  }, [outdoorPulse, loadAll])

  useEffect(() => subscribe((msg) => {
    if (msg.type === 'reading' && msg.data) {
      setIndoorRows((prev) => {
        const index = prev.findIndex((r) => r.minute === msg.data.minute)
        if (index >= 0) {
          const next = [...prev]
          next[index] = msg.data
          return next
        }
        return [...prev, msg.data]
      })
      setInsights((prev) => ({ ...prev, latest: msg.data }))
    }
  }), [subscribe])

  useEffect(() => {
    const timer = setInterval(() => forceTick((n) => n + 1), 30_000)
    return () => clearInterval(timer)
  }, [])

  const latest = liveLatest || localLatest || insights.latest
  const current = liveOutdoor || outdoor?.current
  const place = livePlace || insights.location || outdoor?.location

  const inPm = latest?.pm25 ?? null
  const outPm = current?.pm25 ?? null
  const diffPct = inPm != null && outPm != null && outPm > 0 ? Math.round(((inPm - outPm) / outPm) * 100) : null

  const ind = insights.indoor_summary_24h || {}
  const out = insights.outdoor_summary_24h || {}
  const peak = insights.peak_24h
  const days = insights.first_reading_at
    ? Math.max(1, Math.ceil((Date.now() - new Date(insights.first_reading_at)) / 86_400_000))
    : null

  const chart = useMemo(() => {
    const cutoff = Date.now() - windowHours * 3600 * 1000
    let indoor = indoorRows.filter((r) => r.minute * 1000 >= cutoff)
    const outdoorData = outdoorRows.filter((r) => r.hour * 1000 >= cutoff && r.pm25 != null)
    if (windowHours > 24 && indoor.length > 2000) {
      const buckets = new Map()
      indoor.forEach((r) => {
        const h = Math.floor(r.minute / 3600) * 3600
        const entry = buckets.get(h) || { sum: 0, n: 0 }
        entry.sum += r.pm25
        entry.n += 1
        buckets.set(h, entry)
      })
      indoor = [...buckets].map(([h, entry]) => ({ minute: h, pm25: entry.sum / entry.n }))
    }
    const times = [...indoor.map((r) => r.minute), ...outdoorData.map((r) => r.hour)]
    const t0 = times.length ? Math.min(...times) * 1000 : cutoff
    const t1 = times.length ? Math.max(...times) * 1000 : Date.now()
    const yMax = Math.ceil(Math.max(50, ...indoor.map((r) => r.pm25), ...outdoorData.map((r) => r.pm25)) / 50) * 50
    return {
      t0, t1, yMax,
      series: [
        { name: 'Indoor', color: '#38bdf8', fill: true, data: indoor.map((r) => ({ t: r.minute * 1000, v: r.pm25 })) },
        { name: 'Outdoor', color: '#a855f7', dashed: true, width: 2.2, opacity: 0.9, data: outdoorData.map((r) => ({ t: r.hour * 1000, v: r.pm25 })) },
      ],
    }
  }, [indoorRows, outdoorRows, windowHours])

  const heat = useMemo(() => {
    const inBuckets = Array.from({ length: 24 }, () => ({ sum: 0, n: 0 }))
    const outBuckets = Array.from({ length: 24 }, () => ({ sum: 0, n: 0 }))
    indoorRows.forEach((r) => {
      const h = localHour(r.minute)
      inBuckets[h].sum += r.pm25
      inBuckets[h].n += 1
    })
    outdoorRows.forEach((r) => {
      if (r.pm25 == null) return
      const h = localHour(r.hour)
      outBuckets[h].sum += r.pm25
      outBuckets[h].n += 1
    })
    const indoorAverages = inBuckets.map((b) => (b.n ? b.sum / b.n : null))
    // Derive this from the same local-hour buckets the heat map draws, not
    // from the server's hourly_pattern (which is bucketed in UTC and would
    // disagree with the highlighted cell for non-UTC users).
    const bestHour = indoorAverages.reduce(
      (best, avg, h) => (avg != null && (best == null || avg < indoorAverages[best]) ? h : best),
      null,
    )
    const build = (buckets) => buckets.map((b, h) => {
      const avg = b.n ? b.sum / b.n : null
      return (
        <div
          className="heat"
          key={h}
          style={{ background: heatColor(avg) }}
          title={`${String(h).padStart(2, '0')}:00 — avg ${avg == null ? 'no data' : `${fmtNum(avg)} µg/m³ (${b.n} samples)`}`}
        >
          {avg == null ? '' : Math.round(avg)}
        </div>
      )
    })
    return { indoor: build(inBuckets), outdoor: build(outBuckets), bestHour }
  }, [indoorRows, outdoorRows])

  const tableRows = useMemo(() => {
    const byHour = new Map(outdoorRows.filter((r) => r.pm25 != null).map((r) => [r.hour, r.pm25]))
    return indoorRows.slice(-100).reverse().map((r) => {
      const o = byHour.get(Math.floor(r.minute / 3600) * 3600)
      return { ...r, outdoor: o, diff: o != null ? r.pm25 - o : null }
    })
  }, [indoorRows, outdoorRows])

  const airColor = category(inPm).color
  const diffColor = diffPct == null ? undefined : diffPct > 20 ? '#f87171' : diffPct < -20 ? '#34d399' : '#fbbf24'

  const compareStats = [
    {
      label: 'Indoor · now', large: true, color: '#38bdf8',
      icon: <Icon><><path d="M4 10h11a3 3 0 1 0-3-3" /><path d="M4 14h13a3 3 0 1 1-3 3" /></></Icon>,
      value: inPm == null ? '—' : Math.round(inPm), unit: 'µg/m³',
      note: `AQI ${category(inPm).aqi ?? '—'}${latest ? ` · ${dateTimeLabel(new Date(latest.recorded_at).getTime())}` : ''}`,
    },
    {
      label: 'Outdoor · now', large: true, color: '#a855f7',
      icon: <Icon><><circle cx="12" cy="12" r="4" /><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4" /></></Icon>,
      value: outPm == null ? '—' : fmtNum(outPm), unit: 'µg/m³',
      note: current
        ? `Updated ${timeLabel(new Date(current.fetched_at).getTime())}`
        : place ? 'Fetching outdoor data…' : 'Set a location to compare',
    },
    {
      label: 'Difference', large: true, color: diffColor,
      icon: <Icon><><path d="M7 14l4-4 3 3 4-5" /><path d="M14 8h4v4" /></></Icon>,
      value: diffPct == null ? '—' : `${diffPct > 0 ? '+' : ''}${diffPct}%`,
      note: diffPct == null
        ? 'Indoor vs outdoor PM2.5'
        : `Indoor is ${Math.abs(inPm - outPm).toFixed(0)} µg/m³ ${diffPct >= 0 ? 'higher' : 'lower'} than outdoor`,
    },
  ]

  const summaryStats = [
    {
      label: 'Indoor avg · 24h', colSpan: 2, color: '#38bdf8',
      icon: <Icon><path d="M4 18V9m6 9V5m6 13v-7m4 7H2" /></Icon>,
      value: ind.avg_pm25 ?? '—', unit: ind.avg_pm25 != null ? 'µg/m³' : undefined,
    },
    {
      label: 'Outdoor avg · 24h', colSpan: 2, color: '#a855f7',
      icon: <Icon><path d="M4 18V9m6 9V5m6 13v-7m4 7H2" /></Icon>,
      value: out.avg_pm25 ?? '—', unit: out.avg_pm25 != null ? 'µg/m³' : undefined,
    },
    {
      label: 'Indoor peak · 24h', colSpan: 2,
      icon: <Icon><path d="M12 20V4m0 0-5 5m5-5 5 5" /></Icon>,
      value: peak ? Math.round(peak.pm25) : '—',
      note: peak ? `at ${timeLabel(peak.minute * 1000)}` : undefined,
    },
    {
      label: 'Cleanest hour', colSpan: 2,
      icon: <Icon><path d="M12 3a9 9 0 1 0 9 9" /><path d="M12 7v5l3 2" /></Icon>,
      value: heat.bestHour == null ? '—' : `${String(heat.bestHour).padStart(2, '0')}:00`,
      note: 'Local time · matches the heat map',
    },
    {
      label: 'Total readings', colSpan: 2,
      icon: <Icon><><circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" /></></Icon>,
      value: insights.total_readings || 0,
    },
    {
      label: 'Days recorded', colSpan: 2,
      icon: <Icon><><rect x="3" y="5" width="18" height="16" rx="2" /><path d="M3 10h18M8 3v4m8-4v4" /></></Icon>,
      value: days ?? '—',
    },
  ]

  return (
    <>
      <div className="page-head">
        <div>
          <h2>Insights</h2>
          <div className="sub">Everything your purifier has recorded, compared with the air outside.</div>
          {cached && (
            <span className="cached-badge" title="Saved readings; the next successful connection refreshes them automatically.">
              Cached · not live{lastUpdated ? ` · ${ageLabel(lastUpdated, now)}` : ''}
            </span>
          )}
        </div>
        <div className="head-actions">
          <a
            className={`btn${online ? '' : ' is-disabled'}`}
            href={online ? '/api/export.csv' : undefined}
            aria-disabled={!online}
            onClick={(event) => { if (!online) event.preventDefault() }}
          >
            Export CSV
          </a>
          <button className="btn primary" onClick={() => setModalOpen(true)}>
            Set location
          </button>
        </div>
      </div>

      <StatBento stats={compareStats} columns={3} rowHeight={122} glowColor={airColor} className="compare-bento" />

      <div className="card location-strip">
        <div className="loc-left">
          <div className="loc-icon">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M12 21s7-6.3 7-11a7 7 0 1 0-14 0c0 4.7 7 11 7 11Z" />
              <circle cx="12" cy="10" r="2.5" />
            </svg>
          </div>
          <div>
            <div className="loc-name">{place ? place.name : 'No location set'}</div>
            <div className="loc-meta">
              {place
                ? `${Number(place.latitude).toFixed(5)}, ${Number(place.longitude).toFixed(5)} · exact coordinates stored`
                : 'Add your exact location to compare indoor and outdoor air quality.'}
            </div>
          </div>
        </div>
        <div className="loc-badges">
          <span className="badge-inline">Outdoor AQI <b>{current?.us_aqi != null ? Math.round(current.us_aqi) : '—'}</b></span>
          <span className="badge-inline">Open-Meteo · CAMS</span>
        </div>
      </div>

      <div className="card verdict">
        {ind.avg_pm25 != null && out.avg_pm25 != null && out.avg_pm25 > 0 ? (
          <>
            Over the last 24 hours your purifier averaged <b>{ind.avg_pm25} µg/m³</b> indoors while outside averaged{' '}
            <b>{out.avg_pm25} µg/m³</b> — indoor air was{' '}
            <b>{Math.round((ind.avg_pm25 - out.avg_pm25) / out.avg_pm25 * 100) >= 0
              ? `${Math.round((ind.avg_pm25 - out.avg_pm25) / out.avg_pm25 * 100)}% higher`
              : `${Math.abs(Math.round((ind.avg_pm25 - out.avg_pm25) / out.avg_pm25 * 100))} lower`}</b>.
            You've logged <b>{ind.total || 0}</b> one-minute readings so far.
          </>
        ) : ind.avg_pm25 != null ? (
          <>
            Over the last 24 hours your purifier averaged <b>{ind.avg_pm25} µg/m³</b> indoors across{' '}
            <b>{ind.total || 0}</b> one-minute readings. Set a location to add outdoor comparisons.
          </>
        ) : (
          'Loading your air-quality story…'
        )}
      </div>

      <StatBento stats={summaryStats} columns={6} rowHeight={92} glowColor={airColor} className="summary-bento" />

      <div className="card panel">
        <div className="panel-head">
          <div>
            <h3 className="panel-title">Indoor vs outdoor</h3>
            <div className="panel-sub">Hourly averages · hover for values</div>
          </div>
          <div className="panel-controls">
            <div className="legend">
              <span><i style={{ background: '#38bdf8' }} />Indoor</span>
              <span><i style={{ background: '#a855f7' }} />Outdoor</span>
            </div>
            <div className="tabs">
              {HOURS.map((h) => (
                <button
                  key={h}
                  className={`tab ${windowHours === h ? 'active' : ''}`}
                  onClick={() => setWindowHours(h)}
                >
                  {h === 168 ? '7d' : `${h}h`}
                </button>
              ))}
            </div>
          </div>
        </div>
        {chart.series.some((s) => s.data.length > 0) ? (
          <LineChart
            key={windowHours}
            series={chart.series}
            domain={[chart.t0, chart.t1]}
            yMax={chart.yMax}
            height={290}
            gradientId="compareFade"
            ariaLabel="Indoor and outdoor PM2.5 comparison"
            tooltip={(hover) => (
              <>
                <b>{dateTimeLabel(hover.bySeries.Indoor?.t || hover.bySeries.Outdoor?.t || Date.now())}</b><br />
                <span style={{ color: '#38bdf8' }}>Indoor {hover.bySeries.Indoor ? Math.round(hover.bySeries.Indoor.v) : '—'}</span>
                {' · '}
                <span style={{ color: '#c084fc' }}>Outdoor {hover.bySeries.Outdoor ? fmtNum(hover.bySeries.Outdoor.v) : '—'}</span> µg/m³
              </>
            )}
          />
        ) : (
          <div className="empty">No data in this window yet.</div>
        )}
      </div>

      <div className="card panel">
        <div className="panel-head">
          <div>
            <h3 className="panel-title">Hourly pattern</h3>
            <div className="panel-sub">Average PM2.5 by hour of day, across the last 7 days</div>
          </div>
        </div>
        <div className="heat-row"><div className="heat-label">Indoor</div><div className="heat-cells">{heat.indoor}</div></div>
        <div className="heat-row"><div className="heat-label">Outdoor</div><div className="heat-cells">{heat.outdoor}</div></div>
        <div className="heat-row"><div /><div className="heat-hours">{Array.from({ length: 24 }, (_, h) => <span key={h}>{String(h).padStart(2, '0')}</span>)}</div></div>
      </div>

      <div className="card panel">
        <div className="panel-head">
          <div>
            <h3 className="panel-title">All readings</h3>
            <div className="panel-sub">Most recent 100 minutes · indoor reading with the matching outdoor hour</div>
          </div>
          <span className="badge-inline">{tableRows.length} rows</span>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>Time</th><th>Indoor PM2.5</th><th>Outdoor PM2.5</th><th>Difference</th><th>Fan</th><th>Mode</th><th>Source</th></tr>
            </thead>
            <tbody>
              {tableRows.map((r) => (
                <tr key={r.minute}>
                  <td>{dateTimeLabel(r.minute * 1000)}</td>
                  <td className="num">{Math.round(r.pm25)}</td>
                  <td>{r.outdoor == null ? '—' : fmtNum(r.outdoor)}</td>
                  <td className={r.diff == null ? '' : r.diff > 0 ? 'up' : 'down'}>
                    {r.diff == null ? '—' : `${r.diff > 0 ? '+' : ''}${Math.round(r.diff)}`}
                  </td>
                  <td>{r.fan_speed ?? '—'}</td>
                  <td>{r.mode ?? '—'}</td>
                  <td>{r.source ?? '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <div className="page-footer">
        Data from your Qubo Q200 and Open-Meteo (CAMS). <a href="/">← Back to dashboard</a>
      </div>

      <LocationModal
        open={modalOpen}
        onClose={() => setModalOpen(false)}
        place={place}
        onSaved={loadAll}
      />
    </>
  )
}
