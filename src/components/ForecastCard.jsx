import { useEffect, useState } from 'react'
import { getForecast } from '../lib/api'
import { ageLabel } from '../lib/format'
import { forecastMessage } from '../lib/forecast'
import { useLive } from '../hooks/useLive'
import { useNow } from '../hooks/useNow'

/** Shadow forecast: compares predictions with later readings, never controls. */
export default function ForecastCard() {
  const { forecast, connection } = useLive()
  const now = useNow()
  const [accuracy, setAccuracy] = useState(null)
  const [restForecast, setRestForecast] = useState(null)

  useEffect(() => {
    let active = true
    const controller = new AbortController()
    const load = () => {
      getForecast(controller.signal)
        .then((data) => {
          if (!active) return
          setAccuracy(data?.accuracy || null)
          if (data?.current) setRestForecast(data.current)
        })
        .catch(() => { /* offline: keep the last known scores and forecast */ })
    }
    load()
    const timer = setInterval(load, 300_000)
    return () => { active = false; controller.abort(); clearInterval(timer) }
  }, [])

  // SSE normally supplies the newest forecast. REST is the fallback when the
  // stream is down or its forecast is unavailable; a newer *unavailable* SSE
  // result must not hide an older, usable REST result.
  const sseUsable = !!forecast?.available
  const shown = restForecast?.available
    && (!sseUsable || (restForecast.at_minute ?? 0) > (forecast.at_minute ?? 0))
    ? restForecast
    : forecast
  const message = forecastMessage(shown, accuracy)
  // A forecast restored from SQLite on restart is not necessarily current,
  // even when the SSE socket says live: the next reading may not have arrived.
  const forecastAt = shown?.at_minute ? shown.at_minute * 1000 : null
  const stale = forecastAt != null && now - forecastAt > 5 * 60_000

  return (
    <section className="card forecast-card" data-tone={message.tone} aria-labelledby="forecast-heading">
      <div className="forecast-card__head">
        <span className="eyebrow" id="forecast-heading">Where the air is heading</span>
        <span className="badge-inline">Next 60 min</span>
      </div>
      <p className="forecast-card__headline" aria-live="polite">{message.headline}</p>
      <p className="forecast-card__meta">
        {message.detail}
        {connection === 'live' ? '' : ' · cached'}
        {stale ? ` · last forecast ${ageLabel(forecastAt, now)}` : ''}
      </p>
      <p className="forecast-card__foot">Shadow only — never changes the fan.</p>
    </section>
  )
}
