import { useEffect, useRef, useState } from 'react'
import Dither from './Dither'
import { useLive } from '../hooks/useLive'
import { band, category } from '../lib/format'

// Dark-to-light palettes for each air-quality band. The dither shader indexes
// into these, so the whole atmosphere shifts with the live PM2.5 reading.
const PALETTES = {
  waiting: ['#08111f', '#0d2036', '#12344f', '#0e4152', '#155269'],
  good: ['#04150f', '#082b20', '#0d4634', '#11694c', '#1a9a6c'],
  moderate: ['#171206', '#2d2109', '#45300d', '#634412', '#9a6b1a'],
  sensitive: ['#170d06', '#2d1a09', '#45260d', '#633610', '#9a5216'],
  unhealthy: ['#170608', '#2d0b10', '#451017', '#63161f', '#9a2030'],
  very: ['#100617', '#1f0b2d', '#301043', '#45165e', '#702689'],
  hazardous: ['#17040a', '#2d0713', '#450b1e', '#630f2a', '#a0143c'],
}

const FADE_MS = 1600

const hexToRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const rgbToHex = (rgb) => `#${rgb.map((v) => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0')).join('')}`
const mixColors = (from, to, t) => to.map((hex, i) => {
  const a = hexToRgb(from[i])
  const b = hexToRgb(hex)
  return rgbToHex(a.map((v, j) => v + (b[j] - v) * t))
})

/** The React Bits Dither background, retinted by the current indoor PM2.5 band. */
export default function AtmosphericDither() {
  const { latest } = useLive()
  const pm = latest?.pm25 ?? null
  const currentBand = band(pm)
  const target = PALETTES[currentBand]

  const [palette, setPalette] = useState(target)
  const paletteRef = useRef(target)
  const frameRef = useRef(0)

  useEffect(() => {
    const from = paletteRef.current
    const start = performance.now()

    const tick = (now) => {
      const t = Math.min(1, (now - start) / FADE_MS)
      const eased = t * t * (3 - 2 * t)
      const next = mixColors(from, target, eased)
      paletteRef.current = next
      setPalette(next)
      if (t < 1) frameRef.current = requestAnimationFrame(tick)
    }

    cancelAnimationFrame(frameRef.current)
    frameRef.current = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frameRef.current)
  }, [target])

  return (
    <Dither
      palette={palette}
      waveColor={category(pm).color}
      pixelSize={3}
      waveSpeed={0.14}
      waveFrequency={2.4}
      waveAmplitude={0.5}
      scale={0.95}
      contrast={1.35}
      brightness={0.06}
      ditherMode="bayer"
      mouseEffect="reveal"
      mouseRadius={0.7}
      mouseStrength={0.8}
      trail={0.45}
      clickRipple
      intro
      dpr={1}
    />
  )
}
