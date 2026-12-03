import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getHypothesis } from '../lib/api'
import { dateTimeLabel, fmtNum } from '../lib/format'
import LineChart from './LineChart'

const WINDOWS = [24, 48, 96]

/** Visual test of the "warm room + cool outside → post-sunset polluted leak" theory. */
export default function NightAirLab({ outdoorPulse = 0 }) {
  const [hours, setHours] = useState(48)
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  // Ignore responses from a request that has since been superseded.
  const requestId = useRef(0)
  const load = useCallback(async () => {
    const id = ++requestId.current
    setLoading(true)
    try {
      const result = await getHypothesis(hours)
      if (id !== requestId.current) return
      setData(result)
      setError(null)
    } catch (err) {
      if (id === requestId.current) {
        setError(err.message || 'Could not load the analysis')
        setData(null) // never show a previous verdict as the current result
      }
    } finally {
      if (id === requestId.current) setLoading(false)
    }
  }, [hours])

  // Keep the pulse/interval effects independent of `hours` so switching
  // windows does not issue the same request twice.
  const loadRef = useRef(load)
  loadRef.current = load

  useEffect(() => { load() }, [load])
  useEffect(() => {
    const timer = setInterval(() => loadRef.current(), 120_000)
    return () => clearInterval(timer)
  }, [])
  useEffect(() => { if (outdoorPulse > 0) loadRef.current() }, [outdoorPulse])

  const chart = useMemo(() => {
    const rows = (data?.series || []).filter((r) => r.indoor_pm25 != null || r.outdoor_pm25 != null)
    if (!rows.length) return null
    const temps = rows.map((r) => r.temp).filter((v) => v != null)
    const t0 = rows[0].hour * 1000
    const t1 = rows[rows.length - 1].hour * 1000
    const pmMax = Math.max(50, ...rows.map((r) => r.indoor_pm25 || 0), ...rows.map((r) => r.outdoor_pm25 || 0))
    const series = [
      {
        name: 'Indoor',
        color: '#38bdf8',
        fill: true,
        data: rows.filter((r) => r.indoor_pm25 != null).map((r) => ({ t: r.hour * 1000, v: r.indoor_pm25 })),
      },
      {
        name: 'Outdoor',
        color: '#a855f7',
        dashed: true,
        width: 2.2,
        data: rows.filter((r) => r.outdoor_pm25 != null).map((r) => ({ t: r.hour * 1000, v: r.outdoor_pm25 })),
      },
    ]
    let yMinRight = 0
    let yMaxRight = 30
    if (temps.length) {
      yMinRight = Math.floor(Math.min(...temps) / 5) * 5 - 2
      yMaxRight = Math.ceil(Math.max(...temps) / 5) * 5 + 2
      series.push({
        name: 'Outside temp',
        color: '#fb923c',
        axis: 'right',
        width: 2,
        opacity: 0.9,
        data: rows.filter((r) => r.temp != null).map((r) => ({ t: r.hour * 1000, v: r.temp })),
      })
    }
    return {
      series,
      domain: [t0, t1],
      yMax: Math.ceil(pmMax / 50) * 50,
      yMinRight,
      yMaxRight,
      markers: (data?.sun_events || []).map((e) => ({ t: e.sunset * 1000, label: 'SUNSET' })),
    }
  }, [data])

  const m = data?.metrics || {}
  const checks = data?.checks || []
  const score = data?.score ?? 0
  const strong = score >= 4
  const weak = score < 2

  return (
    <div className="card panel lab-panel">
      <div className="panel-head">
        <div>
          <h3 className="panel-title">Night Air Lab</h3>
          <div className="panel-sub">Does the post-sunset cool-down pull outdoor pollution into the room?</div>
        </div>
        <div className="panel-controls">
          <div className="legend">
            <span><i style={{ background: '#38bdf8' }} />Indoor PM</span>
            <span><i style={{ background: '#a855f7' }} />Outdoor PM</span>
            <span><i style={{ background: '#fb923c' }} />Outside °C</span>
            <span><i style={{ background: '#fbbf24' }} />Sunset</span>
          </div>
          <div className="tabs">
            {WINDOWS.map((h) => (
              <button key={h} className={`tab ${hours === h ? 'active' : ''}`} onClick={() => setHours(h)}>
                {h === 96 ? '4d' : `${h}h`}
              </button>
            ))}
          </div>
          <button className="btn" onClick={load} disabled={loading}>{loading ? '…' : 'Refresh'}</button>
        </div>
      </div>

      {loading && !data && <div className="empty">Analysing the last {hours} hours…</div>}
      {error && <div className="empty">{error}</div>}
      {data && !data.available && <div className="empty">{data.reason || 'Not enough data yet.'}</div>}

      {data?.available && (
        <>
          <div className={`lab-verdict ${strong ? 'strong' : weak ? 'weak' : 'mixed'}`} role="status">
            <span className="lab-score">{score}/{checks.length}</span>
            <span>{data.verdict}</span>
          </div>

          {chart && (
            <LineChart
              key={hours}
              series={chart.series}
              domain={chart.domain}
              yMax={chart.yMax}
              yMinRight={chart.yMinRight}
              yMaxRight={chart.yMaxRight}
              rightLabel="°C"
              markers={chart.markers}
              height={300}
              gradientId="labFade"
              ariaLabel="Indoor and outdoor PM2.5 with outside temperature and sunset markers"
              tooltip={(hover) => {
                const by = hover.bySeries
                const t = by.Indoor?.t || by.Outdoor?.t || by['Outside temp']?.t || Date.now()
                return (
                  <>
                    <b>{dateTimeLabel(t)}</b><br />
                    <span style={{ color: '#38bdf8' }}>Indoor {by.Indoor ? Math.round(by.Indoor.v) : '—'}</span>
                    {' · '}
                    <span style={{ color: '#c084fc' }}>Outdoor {by.Outdoor ? fmtNum(by.Outdoor.v) : '—'}</span> µg/m³<br />
                    <span style={{ color: '#fb923c' }}>Outside {by['Outside temp'] ? `${fmtNum(by['Outside temp'].v)} °C` : '—'}</span>
                  </>
                )
              }}
            />
          )}

          <div className="lab-grid">
            <div className="lab-metric">
              <span>Best lag</span>
              <b>{m.best_lag != null ? `${m.best_lag} h` : '—'}</b>
              <small>{m.best_r != null ? `change correlation r = ${m.best_r}` : 'not enough paired hours'}</small>
            </div>
            <div className="lab-metric">
              <span>Indoor / outdoor · around sunset</span>
              <b>{m.ratio_early ?? '—'}</b>
              <small>{m.ratio_hours?.early || 0} hours of data</small>
            </div>
            <div className="lab-metric">
              <span>Indoor / outdoor · 2-6 h later</span>
              <b>{m.ratio_late ?? '—'}</b>
              <small>{m.ratio_hours?.late || 0} hours of data</small>
            </div>
            <div className="lab-metric">
              <span>Rise after sunset</span>
              <b>{m.onset_delay_h != null ? `${m.onset_delay_h} h` : '—'}</b>
              <small>median across nights</small>
            </div>
            <div className="lab-metric">
              <span>Clean-up half-life · day</span>
              <b>{m.day_half_life_min != null ? `${m.day_half_life_min} min` : '—'}</b>
              <small>shorter is faster</small>
            </div>
            <div className="lab-metric">
              <span>Clean-up half-life · night</span>
              <b>{m.night_half_life_min != null ? `${m.night_half_life_min} min` : '—'}</b>
              <small>longer supports poor mixing</small>
            </div>
            <div className="lab-metric">
              <span>Outside cooling after sunset</span>
              <b>{m.outdoor_cooling_c != null ? `${m.outdoor_cooling_c} °C` : '—'}</b>
              <small>afternoon vs late night</small>
            </div>
          </div>

          <div className="lab-section-title">Evidence chain</div>
          <ul className="lab-checks">
            {checks.map((c) => (
              <li key={c.id} className={c.pass ? 'pass' : 'fail'}>
                <span className="lab-tick">{c.pass ? '✓' : '✕'}</span>
                <span><b>{c.label}</b><small>{c.detail}</small></span>
              </li>
            ))}
          </ul>

          <div className="lab-note">
            <p><b>What this can and cannot show.</b> {data.climate_note}</p>
            {(data.data_notes || []).map((note) => <p key={note}>{note}</p>)}
            <p>A pass means the timing is <i>consistent</i> with a stack draught, not that one was measured. A fail means this window does not support the theory.</p>
          </div>
        </>
      )}
    </div>
  )
}
