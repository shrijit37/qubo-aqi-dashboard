import test from 'node:test'
import assert from 'node:assert/strict'

import { pm25ToAqi, aqiBand, categoryFromAqi, toWidgetSnapshot } from '../src/lib/aqi.ts'
import { pm25ToAqi as webAqi, band as webBand, category as webCategory } from '../../src/lib/format.js'

test('mobile EPA PM2.5 → AQI matches the web dashboard', () => {
  for (let pm = 0; pm <= 500; pm += 0.5) {
    assert.equal(pm25ToAqi(pm), webAqi(pm), `AQI mismatch at PM2.5 ${pm}`)
    assert.equal(aqiBand(pm25ToAqi(pm)), webBand(pm), `band mismatch at PM2.5 ${pm}`)
    assert.equal(categoryFromAqi(pm25ToAqi(pm)).label, webCategory(pm).label)
    assert.equal(categoryFromAqi(pm25ToAqi(pm)).color, webCategory(pm).color)
  }
  assert.equal(pm25ToAqi(null), null)
})

test('widget snapshot carries the live AQI and supporting readings', () => {
  const snapshot = {
    aqi: 134,
    pm25: 47.2,
    category: 'Unhealthy for sensitive groups',
    color: '#ff7e00',
    outdoor_aqi: 88,
    fan_speed: 3,
    mode: 'manual',
    direction: 'down',
    updated_at: '2026-12-26T00:01:00+00:00',
    fresh: true,
    location_name: 'Home',
  }
  const widget = toWidgetSnapshot(snapshot)
  assert.equal(widget.aqi, '134')
  assert.equal(widget.pm25, '47')
  assert.equal(widget.outdoorAqi, '88')
  assert.equal(widget.fan, 'manual · 3')
  assert.equal(widget.color, '#ff7e00')
  assert.equal(widget.location, 'Home')
  assert.equal(widget.fresh, true)

  assert.equal(toWidgetSnapshot({ ...snapshot, fresh: false }).color, '#94a3b8')
})
