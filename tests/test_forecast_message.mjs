import test from 'node:test'
import assert from 'node:assert/strict'
import { forecastMessage } from '../src/lib/forecast.js'

const base = {
  available: true,
  direction: 'steady',
  improvement_status: 'expected',
  improvement_min: 5,
  target_band: 'moderate',
  anchor_aqi: 101,
}

test('shows an expected crossing even when the slope is classified steady', () => {
  const message = forecastMessage(base, null)
  assert.match(message.headline, /^Drifting down — could reach Moderate in ~5 min/)
})

test('improving slopes keep the stronger wording', () => {
  const message = forecastMessage({ ...base, direction: 'improving' }, null)
  assert.match(message.headline, /^Trending down — could reach Moderate in ~5 min/)
})

test('sensitive-group target is spelled out instead of sounding like a worsening', () => {
  const message = forecastMessage({ ...base, target_band: 'sensitive', anchor_aqi: 151 }, null)
  assert.match(message.headline, /Unhealthy for sensitive groups band/)
})

test('15-min copy uses the 15-min count, not the total comparison count', () => {
  const message = forecastMessage(base, { comparisons: 120, count_15m: 10, mae_15m: 4.2 })
  assert.match(message.detail, /\(10 live comparisons\)/)
  assert.doesNotMatch(message.detail, /120 live comparisons/)
})

test('no crossing falls back to a non-committal headline', () => {
  const message = forecastMessage({ ...base, improvement_status: 'none', improvement_min: null }, null)
  assert.match(message.headline, /little change expected/)
})
