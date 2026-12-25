import type { Band, Snapshot, WidgetSnapshot } from '../types'

// US EPA PM2.5 breakpoints (µg/m³ -> AQI), identical to src/lib/format.js.
const PM25_BREAKPOINTS = [
  { cLow: 0.0, cHigh: 12.0, aLow: 0, aHigh: 50 },
  { cLow: 12.1, cHigh: 35.4, aLow: 51, aHigh: 100 },
  { cLow: 35.5, cHigh: 55.4, aLow: 101, aHigh: 150 },
  { cLow: 55.5, cHigh: 150.4, aLow: 151, aHigh: 200 },
  { cLow: 150.5, cHigh: 250.4, aLow: 201, aHigh: 300 },
  { cLow: 250.5, cHigh: 350.4, aLow: 301, aHigh: 400 },
  { cLow: 350.5, cHigh: 500.4, aLow: 401, aHigh: 500 },
]

export const BAND_ORDER: Band[] = [
  'good',
  'moderate',
  'sensitive',
  'unhealthy',
  'very',
  'hazardous',
]

export const LEVELS: Record<Exclude<Band, 'waiting'>, { label: string; color: string; note: string }> = {
  good: {
    label: 'Good',
    color: '#00e400',
    note: 'Air quality is satisfactory, and air pollution poses little or no risk.',
  },
  moderate: {
    label: 'Moderate',
    color: '#ffff00',
    note: 'Air quality is acceptable; there may be a risk for unusually sensitive people.',
  },
  sensitive: {
    label: 'Unhealthy for sensitive groups',
    color: '#ff7e00',
    note: 'Sensitive groups may experience health effects; the general public is less likely to be affected.',
  },
  unhealthy: {
    label: 'Unhealthy',
    color: '#ff0000',
    note: 'Some members of the general public may experience health effects; sensitive groups may experience more serious effects.',
  },
  very: {
    label: 'Very unhealthy',
    color: '#8f3f97',
    note: 'Health alert: the risk of health effects is increased for everyone.',
  },
  hazardous: {
    label: 'Hazardous',
    color: '#7e0023',
    note: 'Health warning of emergency conditions: everyone is more likely to be affected.',
  },
}

export function pm25ToAqi(pm: number | null | undefined): number | null {
  if (pm == null || !Number.isFinite(pm)) return null
  const c = Math.round(pm * 10) / 10
  if (c <= 0) return 0
  for (const bp of PM25_BREAKPOINTS) {
    if (c <= bp.cHigh) {
      return Math.round(((bp.aHigh - bp.aLow) / (bp.cHigh - bp.cLow)) * (c - bp.cLow) + bp.aLow)
    }
  }
  return 500
}

export function aqiBand(aqi: number | null | undefined): Band {
  if (aqi == null) return 'waiting'
  if (aqi <= 50) return 'good'
  if (aqi <= 100) return 'moderate'
  if (aqi <= 150) return 'sensitive'
  if (aqi <= 200) return 'unhealthy'
  if (aqi <= 300) return 'very'
  return 'hazardous'
}

export function categoryFromAqi(aqi: number | null) {
  const band = aqiBand(aqi)
  if (band === 'waiting') {
    return {
      band,
      label: 'Waiting for data',
      color: '#94a3b8',
      note: 'Waiting for the first reading from your purifier.',
    }
  }
  return { band, ...LEVELS[band] }
}

export function fmtNum(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return v < 10 ? v.toFixed(1) : Math.round(v).toString()
}

export function timeLabel(iso: string | null | undefined): string {
  if (!iso) return '—'
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return '—'
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
}

export function ageLabel(seconds: number | null | undefined): string {
  if (seconds == null || seconds < 0) return 'unknown age'
  if (seconds < 60) return 'just now'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`
  return `${Math.floor(seconds / 3600)} h ago`
}

export function trendLabel(snapshot: Snapshot): string {
  if (!snapshot.fresh) return 'Cached · not live'
  const direction = snapshot.direction || 'steady'
  if (direction === 'down' && snapshot.target_aqi != null && snapshot.improvement_min != null) {
    return `Trending down — could reach AQI ${snapshot.target_aqi} in ~${snapshot.improvement_min} min`
  }
  if (direction === 'up') return 'Rising — air quality may worsen'
  if (direction === 'down') return 'Drifting down'
  if (snapshot.aqi != null && snapshot.aqi <= 50) return 'Already in the best band'
  return 'Holding steady'
}

export function toWidgetSnapshot(snapshot: Snapshot): WidgetSnapshot {
  const aqi = snapshot.aqi == null ? '—' : String(snapshot.aqi)
  const pm25 = fmtNum(snapshot.pm25)
  const outdoor = snapshot.outdoor_aqi == null ? '—' : String(snapshot.outdoor_aqi)
  const fan = snapshot.fan_speed == null ? '—' : `${snapshot.mode || 'manual'} · ${snapshot.fan_speed}`
  const trend = snapshot.direction || 'steady'
  const fresh = snapshot.fresh
  return {
    aqi,
    category: snapshot.category || 'Waiting for data',
    color: fresh ? snapshot.color || '#94a3b8' : '#94a3b8',
    pm25,
    outdoorAqi: outdoor,
    fan,
    trend,
    updated: timeLabel(snapshot.updated_at),
    fresh,
    location: snapshot.location_name || 'Indoor',
  }
}
