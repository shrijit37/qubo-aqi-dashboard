import { useEffect, useMemo, useRef, useState } from 'react'
import CrystalizedBall from './CrystalizedBall'
import { ballLook, mixColors } from '../lib/aqiBall'

const FADE_MS = 1800

/** Follow AQI colour changes with a short fade instead of an abrupt jump. */
function useSmoothColor(target) {
  const [color, setColor] = useState(target)
  const currentRef = useRef(target)

  useEffect(() => {
    const from = currentRef.current
    if (from === target) return undefined
    const start = performance.now()
    let raf = 0

    const tick = (now) => {
      const t = Math.min(1, (now - start) / FADE_MS)
      const eased = t * t * (3 - 2 * t)
      const next = mixColors(from, target, eased)
      currentRef.current = next
      setColor(next)
      if (t < 1) raf = requestAnimationFrame(tick)
    }

    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target])

  return color
}

/**
 * The React Bits crystal ball as the dashboard's live AQI gauge.
 * Appearance and the overlay both follow the PM2.5-derived US AQI reading.
 */
export default function AqiCrystalBall({ pm25, className = '' }) {
  const { aqi, label, color: targetColor, ...look } = useMemo(() => ballLook(pm25), [pm25])
  const color = useSmoothColor(targetColor)

  const description = aqi == null
    ? 'Air quality reading not available yet'
    : `US AQI ${aqi}, ${label}. PM2.5 ${Math.round(pm25)} micrograms per cubic metre.`

  return (
    <div
      className={`aqi-ball ${className}`.trim()}
      role="img"
      aria-label={description}
      style={{ '--aqi-color': targetColor }}
    >
      <CrystalizedBall {...look} color={color} theme="dark" size={0.64} interactive hoverStrength={0.6} />
      <div className="aqi-ball__readout">
        <span className="aqi-ball__caption">US AQI</span>
        <span className="aqi-ball__value">{aqi ?? '—'}</span>
        <span className="aqi-ball__band">{label}</span>
        <span className="aqi-ball__pm">
          {pm25 == null ? 'Waiting for reading' : `${Math.round(pm25)} µg/m³ PM2.5`}
        </span>
      </div>
    </div>
  )
}
