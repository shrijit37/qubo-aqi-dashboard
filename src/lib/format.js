// US EPA AQI for PM2.5. Concentrations are in µg/m³ (24-hour basis); the index
// is what carries the 0-500 scale and the category/colour breakpoints.
const PM25_BREAKPOINTS = [
  { cLow: 0.0, cHigh: 12.0, aLow: 0, aHigh: 50 },
  { cLow: 12.1, cHigh: 35.4, aLow: 51, aHigh: 100 },
  { cLow: 35.5, cHigh: 55.4, aLow: 101, aHigh: 150 },
  { cLow: 55.5, cHigh: 150.4, aLow: 151, aHigh: 200 },
  { cLow: 150.5, cHigh: 250.4, aLow: 201, aHigh: 300 },
  { cLow: 250.5, cHigh: 350.4, aLow: 301, aHigh: 400 },
  { cLow: 350.5, cHigh: 500.4, aLow: 401, aHigh: 500 },
]

/** Convert a PM2.5 concentration (µg/m³) into an AQI value. */
export function pm25ToAqi(pm) {
  if (pm == null || !Number.isFinite(Number(pm))) return null
  const c = Math.round(Number(pm) * 10) / 10 // EPA truncates to one decimal
  if (c <= 0) return 0
  for (const bp of PM25_BREAKPOINTS) {
    if (c <= bp.cHigh) {
      return Math.round(((bp.aHigh - bp.aLow) / (bp.cHigh - bp.cLow)) * (c - bp.cLow) + bp.aLow)
    }
  }
  return 500
}

// Official EPA category colours and health guidance.
const LEVELS = {
  good: {
    label: 'Good', color: '#00e400',
    note: 'Air quality is satisfactory, and air pollution poses little or no risk.',
  },
  moderate: {
    label: 'Moderate', color: '#ffff00',
    note: 'Air quality is acceptable; there may be a risk for people unusually sensitive to air pollution.',
  },
  sensitive: {
    label: 'Unhealthy for sensitive groups', color: '#ff7e00',
    note: 'Members of sensitive groups may experience health effects. The general public is less likely to be affected.',
  },
  unhealthy: {
    label: 'Unhealthy', color: '#ff0000',
    note: 'Some members of the general public may experience health effects; sensitive groups may experience more serious effects.',
  },
  very: {
    label: 'Very unhealthy', color: '#8f3f97',
    note: 'Health alert: the risk of health effects is increased for everyone.',
  },
  hazardous: {
    label: 'Hazardous', color: '#7e0023',
    note: 'Health warning of emergency conditions: everyone is more likely to be affected.',
  },
}

/** Category band for an AQI index value. */
export function aqiBand(aqi) {
  if (aqi == null) return 'waiting'
  if (aqi <= 50) return 'good'
  if (aqi <= 100) return 'moderate'
  if (aqi <= 150) return 'sensitive'
  if (aqi <= 200) return 'unhealthy'
  if (aqi <= 300) return 'very'
  return 'hazardous'
}

/** Band for a PM2.5 concentration, via the standard AQI conversion. */
export function band(v) {
  return aqiBand(pm25ToAqi(v))
}

/** Full presentation info for an AQI index value. */
export function categoryFromAqi(aqi) {
  const key = aqiBand(aqi)
  if (key === 'waiting') {
    return {
      label: 'Waiting for data', color: '#94a3b8', bg: '#1a2742', aqi: null,
      note: 'Waiting for the first reading from your purifier.',
    }
  }
  const level = LEVELS[key]
  return { ...level, bg: `${level.color}22`, aqi }
}

/** Full presentation info for a PM2.5 reading, including its AQI value. */
export function category(v) {
  return categoryFromAqi(pm25ToAqi(v))
}

export function statusText(s) {
  if (s?.mqtt === 'connected' && s?.subscribed) return 'Live'
  if (s?.mqtt === 'connected') return 'Connected'
  if (s?.mqtt === 'reconnecting') return 'Reconnecting…'
  return 'Connecting…'
}

export function isLive(s) {
  return s?.mqtt === 'connected' && !!s?.subscribed
}

export const fmtNum = (v) => (v == null ? '—' : typeof v === 'number' ? Number(v).toFixed(v < 10 ? 1 : 0) : v)

export const localHour = (ts) => new Date(ts * 1000).getHours()

// AQI-based stops so the heat map reads like the rest of the app: good green,
// moderate yellow, sensitive orange, unhealthy red, then purple. A raw PM2.5
// hue scale never leaves green for everyday concentrations (it needed 270+
// µg/m³ to turn red), which made every cell look identical.
const HEAT_STOPS = [
  [0, 145, 65, 32],
  [50, 70, 75, 38],
  [100, 38, 82, 42],
  [150, 5, 78, 44],
  [200, 320, 60, 40],
  [300, 348, 58, 34],
]

export function heatColor(v) {
  const aqi = pm25ToAqi(v)
  if (aqi == null) return '#1b2742'
  let i = 0
  while (i < HEAT_STOPS.length - 2 && aqi > HEAT_STOPS[i + 1][0]) i += 1
  const [a0, h0, s0, l0] = HEAT_STOPS[i]
  const [a1, h1, s1, l1] = HEAT_STOPS[i + 1]
  const t = Math.min(1, Math.max(0, (aqi - a0) / (a1 - a0)))
  // Interpolate along the shortest hue arc: 5° → 320° must go via red, not
  // back through green (which would make unhealthy cells look clean).
  let delta = h1 - h0
  if (delta > 180) delta -= 360
  if (delta < -180) delta += 360
  const h = (Math.round(h0 + delta * t) + 360) % 360
  const s = Math.round(s0 + (s1 - s0) * t)
  const l = Math.round(l0 + (l1 - l0) * t)
  return `hsl(${h} ${s}% ${l}%)`
}

export function timeLabel(ts, opts = { hour: '2-digit', minute: '2-digit' }) {
  return new Date(ts).toLocaleTimeString([], opts)
}

export function dateTimeLabel(ts) {
  return new Date(ts).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })
}

/** Human age of a cached reading, e.g. "just now", "12 min ago", "3 h ago". */
export function ageLabel(ts, now = Date.now()) {
  const elapsed = Math.max(0, Math.floor((now - ts) / 1000))
  if (elapsed < 60) return 'just now'
  if (elapsed < 3600) return `${Math.floor(elapsed / 60)} min ago`
  if (elapsed < 86_400) return `${Math.floor(elapsed / 3600)} h ago`
  return `${Math.floor(elapsed / 86_400)} d ago`
}

// Catmull-Rom-ish smoothing, same curve the original dashboard used.
export function smoothPath(points) {
  if (!points.length) return ''
  if (points.length === 1) return `M ${points[0].x} ${points[0].y}`
  let d = `M ${points[0].x.toFixed(1)} ${points[0].y.toFixed(1)}`
  for (let i = 0; i < points.length - 1; i++) {
    const p0 = points[i - 1] || points[i]
    const p1 = points[i]
    const p2 = points[i + 1]
    const p3 = points[i + 2] || p2
    const t = 0.18
    d += ` C ${(p1.x + (p2.x - p0.x) * t).toFixed(1)} ${(p1.y + (p2.y - p0.y) * t).toFixed(1)}, ` +
      `${(p2.x - (p3.x - p1.x) * t).toFixed(1)} ${(p2.y - (p3.y - p1.y) * t).toFixed(1)}, ` +
      `${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`
  }
  return d
}
