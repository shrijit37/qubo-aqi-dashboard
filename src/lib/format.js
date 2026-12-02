export const NOTES = {
  good: 'Air quality is good. Enjoy the fresh air.',
  moderate: 'Air quality is acceptable; sensitive people should take note.',
  sensitive: 'Unhealthy for sensitive groups. Consider running your purifier higher.',
  unhealthy: 'Unhealthy air. Keep the purifier running.',
  very: 'Very unhealthy air. Limit time outdoors.',
  hazardous: 'Hazardous air. Stay indoors with filtration on.',
}

export function band(v) {
  if (v == null) return 'waiting'
  if (v <= 50) return 'good'
  if (v <= 100) return 'moderate'
  if (v <= 150) return 'sensitive'
  if (v <= 200) return 'unhealthy'
  if (v <= 300) return 'very'
  return 'hazardous'
}

export function category(v) {
  if (v == null) {
    return {
      label: 'Waiting for data', color: '#94a3b8', bg: '#1a2742',
      note: 'Waiting for the first reading from your purifier.',
    }
  }
  if (v <= 50) return { label: 'Good', color: '#10b981', bg: '#10b98122', note: NOTES.good }
  if (v <= 100) return { label: 'Moderate', color: '#f59e0b', bg: '#f59e0b22', note: NOTES.moderate }
  if (v <= 150) return {
    label: 'Unhealthy for sensitive groups', color: '#f97316', bg: '#f9731622', note: NOTES.sensitive,
  }
  if (v <= 200) return { label: 'Unhealthy', color: '#ef4444', bg: '#ef444422', note: NOTES.unhealthy }
  if (v <= 300) return { label: 'Very unhealthy', color: '#a855f7', bg: '#a855f722', note: NOTES.very }
  return { label: 'Hazardous', color: '#f87171', bg: '#ef444433', note: NOTES.hazardous }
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

export function heatColor(v) {
  if (v == null) return '#1b2742'
  const hue = Math.max(0, Math.min(150, 150 - v * 0.55))
  return `hsl(${hue} 68% 42%)`
}

export function timeLabel(ts, opts = { hour: '2-digit', minute: '2-digit' }) {
  return new Date(ts).toLocaleTimeString([], opts)
}

export function dateTimeLabel(ts) {
  return new Date(ts).toLocaleString([], {
    month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
  })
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
