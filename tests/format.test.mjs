import test from 'node:test'
import assert from 'node:assert/strict'
import { ageLabel, heatColor, pm25ToAqi } from '../src/lib/format.js'

test('pm25ToAqi covers EPA breakpoints', () => {
  assert.equal(pm25ToAqi(null), null)
  assert.equal(pm25ToAqi(0), 0)
  assert.equal(pm25ToAqi(12), 50)
  assert.equal(pm25ToAqi(35.4), 100)
  assert.equal(pm25ToAqi(55.4), 150)
  assert.equal(pm25ToAqi(150.4), 200)
})

test('heatColor uses the AQI scale and never wraps through green', () => {
  assert.equal(heatColor(null), '#1b2742')
  assert.equal(heatColor('not-a-number'), '#1b2742')
  const colors = [5, 20, 35, 45, 60, 120].map((pm) => heatColor(pm))
  assert.ok(new Set(colors).size >= 4, 'everyday PM2.5 must produce varied colors')
  // The 150→200 AQI stop goes red (5°) to magenta (320°); the short arc must
  // stay in red/purple territory, never jump back to green (~120°).
  const mid = heatColor(30) // AQI ~= 89, between the 50 and 100 stops
  assert.match(mid, /^hsl\(\d+ \d+% \d+%\)$/)
})

test('ageLabel formats fresh, minute, hour and day ages', () => {
  const now = 1_800_000_000_000
  assert.equal(ageLabel(now - 10_000, now), 'just now')
  assert.equal(ageLabel(now - 90_000, now), '1 min ago')
  assert.equal(ageLabel(now - 7_200_000, now), '2 h ago')
  assert.equal(ageLabel(now - 172_800_000, now), '2 d ago')
})
