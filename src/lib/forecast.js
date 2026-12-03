import { categoryFromAqi } from './format.js'

const BAND_LABELS = {
  good: 'Good',
  moderate: 'Moderate',
  sensitive: 'Unhealthy for sensitive groups',
  unhealthy: 'Unhealthy',
  very: 'Very unhealthy',
  hazardous: 'Hazardous',
}

const bandLabel = (band) => BAND_LABELS[band] || band || 'a lower band'

/** Pick the forecast to display: newest usable one, or null after invalidation. */
/** Apply a REST response only if it was requested in the current generation. */
export function restForecastUpdate(issued, generation, data) {
  if (issued !== generation) return null
  return {
    current: data?.current ?? null,
    accuracy: data?.accuracy ?? null,
  }
}

export function selectForecast(sse = null, rest = null, restInvalidated = false) {
  // An explicitly applied REST null (or SSE null) invalidates the display even
  // if the other side still carries an older usable forecast.
  if (restInvalidated || (sse === null && !rest?.available)) return null
  const sseUsable = !!sse?.available
  return rest?.available && (!sseUsable || (rest.at_minute ?? 0) > (sse.at_minute ?? 0))
    ? rest
    : sse
}

/**
 * Turn the shadow forecast into honest copy. "Could" matters: this is a
 * damped 30-minute trend, not a promise about the next hour.
 */
export function forecastMessage(forecast, accuracy = null) {
  if (!forecast?.available) {
    return {
      tone: 'waiting',
      headline: 'Collecting trend data — forecast appears after ~12 minutes.',
      detail: 'Experimental shadow forecast · scoring starts once enough minutes are saved.',
    }
  }

  const { direction, improvement_status: status, improvement_min: minutes } = forecast
  // `target_band` is the AQI upper bound of the next lower band, not a
  // guaranteed category change: the air may already be in that band. Quote
  // the threshold so the copy cannot imply a transition that never happens.
  const target = forecast.target_aqi != null
    ? `AQI ${forecast.target_aqi} or better`
    : bandLabel(forecast.target_band)
  let headline
  if (status === 'expected' && minutes != null) {
    // The backend keys this off an actual AQI crossing, which can happen with
    // a small negative slope that is still classified as "steady".
    const trend = direction === 'improving' ? 'Trending down' : 'Drifting down'
    headline = `${trend} — could reach ${target} in ~${minutes} min.`
  } else if (direction === 'worsening') {
    // Check direction first: a rising trend in the good band is still rising.
    headline = 'Rising — air quality may worsen in the next hour.'
  } else if (status === 'already_best') {
    headline = 'Already in the best band — no improvement to forecast.'
  } else if (direction === 'improving') {
    headline = 'Trending down — no band change expected in the next hour.'
  } else {
    const current = categoryFromAqi(forecast.anchor_aqi).label.toLowerCase()
    headline = `Holding around ${current} — little change expected in the next hour.`
  }

  const count15 = accuracy?.count_15m ?? 0
  const mae = accuracy?.mae_15m
  const scoring = count15 > 0 && mae != null
    ? ` · 15-min error ${mae} µg/m³ (${count15} live comparisons)`
    : ' · scoring starts once later readings arrive'

  return {
    tone: direction,
    headline,
    detail: `Experimental shadow forecast · damped 30-minute trend${scoring}`,
  }
}
