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

const COMPASS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']

const compassLabel = (deg) => {
  if (!Number.isFinite(deg)) return null
  return COMPASS[Math.round((((deg % 360) + 360) % 360) / 45) % 8]
}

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
 * The React Bits crystal ball as the dashboard's live dual AQI gauge:
 * the inner orb carries the purifier's indoor reading while the outer region
 * shows the configured location's outdoor AQI, with waves drifting along the
 * local wind direction.
 */
export default function AqiCrystalBall({
  indoorPm25,
  outdoorPm25,
  outdoorAqi,
  outdoorWind,
  size = 0.64,
  className = '',
}) {
  const indoorTarget = useMemo(() => ballLook(indoorPm25), [indoorPm25])
  const outdoorTarget = useMemo(
    () => ballLook(outdoorPm25, outdoorAqi),
    [outdoorPm25, outdoorAqi],
  )
  const indoorBall = useSmoothLook(indoorTarget)
  const outdoorBall = useSmoothLook(outdoorTarget)
  // Shader values ease from the old reading; the text shows the new one at once.
  const { aqi: _aqi, label: _label, ...ballProps } = indoorBall

  const hasOutdoor = outdoorPm25 != null || outdoorAqi != null
  const windDir = outdoorWind?.direction == null ? null : Number(outdoorWind.direction)
  const windSpeed = outdoorWind?.speed == null ? null : Number(outdoorWind.speed)
  const windKnown = Number.isFinite(windDir)
  const windDeg = windKnown ? ((windDir % 360) + 360) % 360 : 0
  const windLabel = windKnown ? compassLabel(windDeg) : null

  const indoorNumber = indoorTarget.aqi == null ? 'unavailable' : Math.round(indoorTarget.aqi)
  const outdoorNumber = outdoorTarget.aqi == null ? 'unavailable' : Math.round(outdoorTarget.aqi)
  const description = `Indoor AQI ${indoorNumber}, ${indoorTarget.label}. ` +
    `${hasOutdoor ? `Outdoor AQI ${outdoorNumber}, ${outdoorTarget.label}.` : 'No outdoor data.'}` +
    `${windKnown ? ` Wind ${windLabel}.` : ''}`

  return (
    <div
      className={`aqi-ball ${className}`.trim()}
      role="img"
      aria-label={description}
      style={{
        '--aqi-color': indoorBall.color,
        '--outdoor-color': hasOutdoor ? outdoorBall.color : '#94a3b8',
      }}
    >
      <CrystalizedBall
        {...ballProps}
        color={indoorBall.color}
        outerColor={hasOutdoor ? outdoorBall.color : null}
        outerGlow={outdoorBall.glow}
        windDir={windKnown ? windDeg : null}
        windSpeed={Number.isFinite(windSpeed) ? windSpeed : null}
        theme="dark"
        size={size}
        interactive
        hoverStrength={0.6}
      />
      <div className="aqi-ball__readout">
        <span className="aqi-ball__caption">Indoor AQI</span>
        <span className="aqi-ball__value">
          {indoorTarget.aqi == null ? '—' : Math.round(indoorTarget.aqi)}
        </span>
        <span className="aqi-ball__band">{indoorTarget.label}</span>
        <span className="aqi-ball__pm">
          {indoorPm25 == null
            ? 'Waiting for reading'
            : `${Math.round(indoorPm25)} µg/m³ · Indoor PM2.5`}
        </span>
      </div>
      <div
        className="aqi-ball__outdoor"
        title={hasOutdoor
          ? `Outdoor AQI ${outdoorNumber} · ${outdoorTarget.label}${windKnown ? ` · Wind ${windLabel}` : ''}`
          : 'Set a location on Insights'}
      >
        <span className="aqi-ball__outdoor-dot" aria-hidden="true" />
        {hasOutdoor ? (
          <>
            <span className="aqi-ball__outdoor-main">
              Outdoor AQI <b>{outdoorTarget.aqi == null ? '—' : Math.round(outdoorTarget.aqi)}</b>
            </span>
            <span className="aqi-ball__outdoor-band">{outdoorTarget.label}</span>
          </>
        ) : (
          <span className="aqi-ball__outdoor-main">Outdoor · no data</span>
        )}
        {windKnown && (
          <span className="aqi-ball__wind">
            <svg viewBox="0 0 12 12" aria-hidden="true" style={{ transform: `rotate(${windDeg}deg)` }}>
              <path
                d="M6 10.5V1.8M6 1.8 3.1 4.7M6 1.8l2.9 2.9"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.6"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
            {windLabel}
            {Number.isFinite(windSpeed) ? ` ${Math.round(windSpeed)} km/h` : ''}
          </span>
        )}
      </div>
    </div>
  )
}
