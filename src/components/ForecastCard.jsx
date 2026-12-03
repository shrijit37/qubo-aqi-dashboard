import { useEffect, useRef, useState } from 'react'
import { getForecast } from '../lib/api'
import { ageLabel } from '../lib/format'
import { forecastMessage, restForecastUpdate, selectForecast } from '../lib/forecast'
import { useLive } from '../hooks/useLive'
import { useNow } from '../hooks/useNow'

/** Shadow forecast: compares predictions with later readings, never controls. */
export default function ForecastCard() {
  const { forecast, connection, subscribe } = useLive()
  const now = useNow()
  const [accuracy, setAccuracy] = useState(null)
  const [restForecast, setRestForecast] = useState(null)
  const [restInvalidated, setRestInvalidated] = useState(false)
  // Bumped on invalidation so a REST request started before a location change
  // cannot land afterwards and resurrect the old place's forecast.
  const generation = useRef(0)

  useEffect(() => {
    let active = true
    const controller = new AbortController()
    const load = () => {
      const issued = generation.current
      getForecast(controller.signal)
        .then((data) => {
          if (!active) return
          const update = restForecastUpdate(issued, generation.current, data)
          if (!update) return
          // An explicit null current means the server has invalidated the
          // forecast (for example after a location change).
          setAccuracy(update.accuracy)
          setRestInvalidated(update.current === null)
          setRestForecast(update.current)
        })
        .catch(() => { /* offline: keep the last known scores and forecast */ })
    }
    load()
    const timer = setInterval(load, 300_000)
    return () => { active = false; controller.abort(); clearInterval(timer) }
  }, [])

  // Generic null-forecast handling: when the server explicitly clears the
  // forecast, drop the REST fallback and its scores, and ignore any in-flight
  // REST response issued before the clear. Listening for the event directly
  // covers cards whose live forecast was already null.
  const invalidate = () => {
    generation.current += 1
    setRestInvalidated(true)
    setRestForecast(null)
    setAccuracy(null)
  }
  useEffect(() => subscribe((message) => {
    if (message?.type !== 'forecast') return
    if (message.forecast === null) invalidate()
    // A newly computed, available forecast supersedes any earlier invalidation.
    else if (message.forecast?.available) setRestInvalidated(false)
  }), [subscribe])

  // Only a real non-null → null transition is an invalidation. On a fresh
  // mount the live forecast is null by default, and invalidating then would
  // discard the first successful /api/forecast response.
  const previousForecast = useRef(forecast)
  useEffect(() => {
    if (previousForecast.current !== null && forecast === null) invalidate()
    else if (forecast?.available) setRestInvalidated(false)
    previousForecast.current = forecast
  }, [forecast])

  // SSE normally supplies the newest forecast. REST is the fallback when the
  // stream is down or its forecast is unavailable; a newer *unavailable* SSE
  // result must not hide an older, usable REST result.
  const shown = selectForecast(forecast, restForecast, restInvalidated)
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
        {connection === 'live' && shown === forecast ? '' : ' · cached'}
        {stale ? ` · last forecast ${ageLabel(forecastAt, now)}` : ''}
      </p>
      <p className="forecast-card__foot">Shadow only — never changes the fan.</p>
    </section>
  )
}
