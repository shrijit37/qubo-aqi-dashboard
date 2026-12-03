import test from 'node:test'
import assert from 'node:assert/strict'
import { forecastMessage, restForecastUpdate, selectForecast } from '../src/lib/forecast.js'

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

test('a null SSE with no usable REST stays empty, but a fresh REST result shows', () => {
  assert.equal(selectForecast(null, null), null)
  const freshRest = { ...base, available: true, at_minute: 100 }
  assert.equal(selectForecast(null, freshRest), freshRest)
})

test('the newest usable forecast wins, including the REST fallback', () => {
  const old = { ...base, at_minute: 100 }
  const fresh = { ...base, at_minute: 200 }
  assert.equal(selectForecast(fresh, old), fresh)
  assert.equal(selectForecast(undefined, old), old)
  const unavailable = { ...base, available: false, at_minute: 300 }
  assert.equal(selectForecast(unavailable, old), old)
})

test('a REST response issued before invalidation is discarded', () => {
  const response = { current: { ...base, available: true, at_minute: 100 }, accuracy: { mae_15m: 4 } }
  // ForecastCard calls this with the generation captured at request time.
  assert.equal(restForecastUpdate(0, 1, response), null)
  assert.deepEqual(restForecastUpdate(1, 1, response), response)
  const cleared = restForecastUpdate(1, 1, { current: null, accuracy: null })
  assert.deepEqual(cleared, { current: null, accuracy: null })
})

test('an unavailable SSE with no REST shows the collecting state', () => {
  const shown = selectForecast({ ...base, available: false, at_minute: 200 }, null)
  assert.equal(shown.available, false)
  assert.match(forecastMessage(shown).headline, /Collecting trend data/)
})

test('an applied REST null clears a still-available SSE forecast', () => {
  const sse = { ...base, available: true, at_minute: 300 }
  assert.equal(selectForecast(sse, null, true), null)
  // A fresh forecast arriving after the clear is no longer invalidated.
  assert.equal(selectForecast(sse, null, false), sse)
})

test('selectForecast always returns a value, never undefined', () => {
  assert.equal(selectForecast(undefined, null), null)
})

test('a worsening trend in the best band still warns about rising air', () => {
  const message = forecastMessage({
    ...base, direction: 'worsening', improvement_status: 'already_best', anchor_aqi: 42,
  }, null)
  assert.match(message.headline, /may worsen/)
  assert.doesNotMatch(message.headline, /Already in the best band/)
})

test('an unavailable SSE cannot mask a usable REST forecast', () => {
  const rest = { ...base, available: true, at_minute: 100 }
  assert.equal(selectForecast({ ...base, available: false, at_minute: 200 }, rest), rest)
})

test('no crossing falls back to a non-committal headline', () => {
  const message = forecastMessage({ ...base, improvement_status: 'none', improvement_min: null }, null)
  assert.match(message.headline, /little change expected/)
})
