import { useEffect, useRef, useState } from 'react'
import Dither from './Dither'
import { useLive } from '../hooks/useLive'
import { band, category } from '../lib/format'

// Dark-to-light palettes derived from the official US EPA AQI category colours,
// so the atmosphere reads as a calm tint of the same colour shown in the badges.
const PALETTES = {
  waiting: ['#08111f', '#0b1a2d', '#102a40', '#0c3342', '#134054'],
  good: ['#04100a', '#072312', '#0b3a1e', '#115d31', '#16a34a'],
  moderate: ['#121100', '#242100', '#3c3700', '#574e00', '#a16207'],
  sensitive: ['#140b00', '#281600', '#442400', '#603400', '#c2410c'],
  unhealthy: ['#140406', '#26060b', '#3e0a11', '#590d18', '#b91c1c'],
  very: ['#0e0510', '#1b0a20', '#2c0e34', '#42144f', '#7e3a86'],
  hazardous: ['#0e0205', '#1c050b', '#2d0813', '#430c1d', '#7e0023'],
}

const FADE_MS = 3000

const hexToRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const rgbToHex = (rgb) => `#${rgb.map((v) => Math.round(Math.max(0, Math.min(255, v))).toString(16).padStart(2, '0')).join('')}`
const mixColors = (from, to, t) => to.map((hex, i) => {
  const a = hexToRgb(from[i])
  const b = hexToRgb(hex)
  return rgbToHex(a.map((v, j) => v + (b[j] - v) * t))
})

/** The React Bits Dither background, retinted by the live PM2.5-derived AQI band. */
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
      waveSpeed={0.03}
      waveFrequency={2.8}
      waveAmplitude={0.24}
      scale={1.15}
      contrast={0.95}
      brightness={-0.02}
      ditherMode="bayer"
      mouseEffect="reveal"
      mouseRadius={0.7}
      mouseStrength={0.6}
      trail={0.35}
      clickRipple
      intro
      dpr={1}
    />
  )
}
