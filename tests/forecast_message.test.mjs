import test from 'node:test'
import assert from 'node:assert/strict'
import { forecastMessage, selectForecast } from '../src/lib/forecast.js'

const base = {
  available: true,
  direction: 'steady',
  improvement_status: 'expected',
  improvement_min: 5,
  target_band: 'moderate',
  target_aqi: 100,
  anchor_aqi: 101,
}

test('shows an expected crossing even when the slope is classified steady', () => {
  const message = forecastMessage(base, null)
  assert.match(message.headline, /^Drifting down — could reach AQI 100 or better in ~5 min/)
})

test('improving slopes keep the stronger wording', () => {
  const message = forecastMessage({ ...base, direction: 'improving' }, null)
  assert.match(message.headline, /^Trending down — could reach AQI 100 or better in ~5 min/)
})

test('the target is an AQI ceiling, not a claimed band transition', () => {
  const message = forecastMessage({ ...base, target_band: 'sensitive', target_aqi: 150, anchor_aqi: 151 }, null)
  assert.match(message.headline, /AQI 150 or better/)
  assert.doesNotMatch(message.headline, /Unhealthy for sensitive groups band/)
})

test('without a numeric target the copy falls back to the band label', () => {
  const message = forecastMessage({ ...base, target_aqi: null }, null)
  assert.match(message.headline, /Moderate/)
})

test('15-min copy uses the 15-min count, not the total comparison count', () => {
  const message = forecastMessage(base, { comparisons: 120, count_15m: 10, mae_15m: 4.2 })
  assert.match(message.detail, /\(10 live comparisons\)/)
  assert.doesNotMatch(message.detail, /120 live comparisons/)
})

test('explicit null clears the card instead of reviving a REST forecast', () => {
  const old = { ...base, at_minute: 100 }
  assert.equal(selectForecast(null, old), null)
})

test('the newest usable forecast wins, including the REST fallback', () => {
  const old = { ...base, at_minute: 100 }
  const fresh = { ...base, at_minute: 200 }
  assert.equal(selectForecast(fresh, old), fresh)
  assert.equal(selectForecast(undefined, old), old)
  const unavailable = { ...base, available: false, at_minute: 300 }
  assert.equal(selectForecast(unavailable, old), old)
})

test('an invalidated REST fallback cannot reappear after an unavailable SSE', () => {
  // Mirrors ForecastCard's generation guard: a REST response issued before a
  // location change is discarded, and an unavailable SSE must not revive it.
  let rest = { ...base, available: true, at_minute: 100 }
  let generation = 0
  generation += 1 // location-change event
  rest = null
  const staleResponse = { ...base, available: true, at_minute: 100 }
  const issuedGeneration = 0
  if (issuedGeneration === generation) rest = staleResponse
  const shown = selectForecast({ ...base, available: false, at_minute: 200 }, rest)
  assert.equal(shown.available, false)
  assert.match(forecastMessage(shown).headline, /Collecting trend data/)
})

test('no crossing falls back to a non-committal headline', () => {
  const message = forecastMessage({ ...base, improvement_status: 'none', improvement_min: null }, null)
  assert.match(message.headline, /little change expected/)
})
