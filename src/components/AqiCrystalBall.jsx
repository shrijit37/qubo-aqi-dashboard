import { useEffect, useMemo, useRef, useState } from 'react'
import CrystalizedBall from './CrystalizedBall'
import { ballLook, mixColors } from '../lib/aqiBall'

const TRANSITION_MS = 1600

// Numeric shader inputs are eased; the rest switch once so the orb reads as a
// single morph rather than a burst of tiny rebuilds.
const SMOOTH_KEYS = [
  'strands', 'crackle', 'flares', 'glow', 'sparks', 'fill',
  'depth', 'sway', 'twinkle', 'haze', 'speed', 'dustSpeed',
]

const lerp = (a, b, t) => a + (b - a) * t

function blendLook(from, to, t) {
  const next = { ...to }
  for (const key of SMOOTH_KEYS) next[key] = lerp(from[key], to[key], t)
  next.color = mixColors(from.color, to.color, t)
  if (t < 1) {
    next.particleCount = from.particleCount
    next.motion = from.motion
    next.particleShape = from.particleShape
  }
  return next
}

/** Ease every visual prop toward the new reading instead of snapping. */
function useSmoothLook(target) {
  const [look, setLook] = useState(target)
  const currentRef = useRef(target)

  useEffect(() => {
    const from = currentRef.current
    if (from === target) return undefined
    const start = performance.now()
    let raf = 0

    const tick = (now) => {
      const t = Math.min(1, (now - start) / TRANSITION_MS)
      const eased = t * t * (3 - 2 * t)
      const next = blendLook(from, target, eased)
      currentRef.current = next
      setLook(next)
      if (t < 1) raf = requestAnimationFrame(tick)
    }

    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [target])

  return look
}

/**
 * The React Bits crystal ball as the dashboard's live AQI gauge.
 * Tap it to swap between the purifier's indoor reading and the outdoor AQI.
 */
export default function AqiCrystalBall({ indoorPm25, outdoorPm25, outdoorAqi, size = 0.64, className = '' }) {
  const [mode, setMode] = useState('indoor')
  const outdoor = mode === 'outdoor'

  const pm25 = outdoor ? outdoorPm25 : indoorPm25
  const target = useMemo(
    () => ballLook(pm25, outdoor ? outdoorAqi : undefined),
    [pm25, outdoor, outdoorAqi],
  )
  const ball = useSmoothLook(target)
  // Shader values ease from the old reading; the text shows the new one at once.
  const { aqi: _aqi, label: _label, ...ballProps } = ball
  const { aqi: shownAqi, label: shownLabel } = target

  const toggle = () => setMode((current) => (current === 'indoor' ? 'outdoor' : 'indoor'))
  const source = outdoor ? 'Outdoor' : 'Indoor'
  const shownNumber = shownAqi == null ? 'unavailable' : Math.round(shownAqi)
  const description = `${source} AQI ${shownNumber}, ${shownLabel}. Tap to show ${outdoor ? 'indoor' : 'outdoor'} AQI.`

  return (
    <button
      type="button"
      className={`aqi-ball ${className}`.trim()}
      onClick={toggle}
      aria-label={description}
      style={{ '--aqi-color': ball.color }}
    >
      <CrystalizedBall {...ballProps} color={ball.color} theme="dark" size={size} interactive hoverStrength={0.6} />
      <div className="aqi-ball__readout" key={mode}>
        <span className="aqi-ball__caption">AQI</span>
        <span className="aqi-ball__value">{shownAqi == null ? '—' : Math.round(shownAqi)}</span>
        <span className="aqi-ball__band">
          {outdoor && pm25 == null && shownAqi == null ? 'No outdoor data' : shownLabel}
        </span>
        <span className="aqi-ball__pm">
          {pm25 == null
            ? outdoor ? 'Set a location on Insights' : 'Waiting for reading'
            : `${Math.round(pm25)} µg/m³ · ${source} PM2.5`}
        </span>
        <span className="aqi-ball__hint">Tap for {outdoor ? 'indoor' : 'outdoor'}</span>
      </div>
    </button>
  )
}
