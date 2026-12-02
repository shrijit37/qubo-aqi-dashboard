import { aqiBand, categoryFromAqi, pm25ToAqi } from './format'

const clamp = (v, min, max) => Math.min(max, Math.max(min, v))

// Each EPA band gets its own "character"; the preset supplies the shader look
// and the numbers below are tuned for this small, dark dashboard gauge.
const BAND_LOOKS = {
  waiting: {
    preset: 'eclipse', strands: 3, motion: 'drift', particleShape: 'round',
    crackle: 0.2, flares: 0.25, glow: 0.5, sparks: 0.1, particleCount: 7000,
    fill: 0.5, depth: 0.7, sway: 0.2, twinkle: 0.3, haze: 0.45,
    speed: 0.7, dustSpeed: 0.6,
  },
  good: {
    preset: 'aurora', strands: 4, motion: 'rise', particleShape: 'round',
    crackle: 0.3, flares: 0.3, glow: 0.65, sparks: 0.18, particleCount: 8000,
    fill: 0.5, depth: 0.6, sway: 0.3, twinkle: 0.4, haze: 0.45,
    speed: 0.8, dustSpeed: 0.7,
  },
  moderate: {
    preset: 'solar', strands: 5, motion: 'orbit', particleShape: 'square',
    crackle: 0.45, flares: 0.5, glow: 0.8, sparks: 0.35, particleCount: 10000,
    fill: 0.5, depth: 0.6, sway: 0.4, twinkle: 0.45, haze: 0.55,
    speed: 0.9, dustSpeed: 0.85,
  },
  sensitive: {
    preset: 'ember', strands: 5, motion: 'rise', particleShape: 'round',
    crackle: 0.6, flares: 0.65, glow: 0.9, sparks: 0.5, particleCount: 12000,
    fill: 0.45, depth: 0.65, sway: 0.45, twinkle: 0.55, haze: 0.65,
    speed: 1, dustSpeed: 1,
  },
  unhealthy: {
    preset: 'plasma', strands: 6, motion: 'rise', particleShape: 'square',
    crackle: 0.75, flares: 0.75, glow: 1, sparks: 0.65, particleCount: 14000,
    fill: 0.4, depth: 0.65, sway: 0.55, twinkle: 0.6, haze: 0.75,
    speed: 1.1, dustSpeed: 1.15,
  },
  very: {
    preset: 'nebula', strands: 7, motion: 'orbit', particleShape: 'square',
    crackle: 0.9, flares: 0.6, glow: 1.15, sparks: 0.75, particleCount: 16000,
    fill: 0.4, depth: 0.7, sway: 0.65, twinkle: 0.7, haze: 0.85,
    speed: 1.2, dustSpeed: 1.3,
  },
  hazardous: {
    preset: 'plasma', strands: 8, motion: 'orbit', particleShape: 'square',
    crackle: 1, flares: 0.85, glow: 1.3, sparks: 0.9, particleCount: 18000,
    fill: 0.35, depth: 0.8, sway: 0.75, twinkle: 0.8, haze: 0.95,
    speed: 1.35, dustSpeed: 1.4,
  },
}

const hexToRgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16))
const rgbToHex = (rgb) => `#${rgb.map((v) => Math.round(clamp(v, 0, 255)).toString(16).padStart(2, '0')).join('')}`

/** Blend an EPA colour toward white so very dark hues (e.g. maroon) still glow. */
export const liftColor = (hex, amount = 0.16) =>
  rgbToHex(hexToRgb(hex).map((v) => v + (255 - v) * amount))

/** Smoothly interpolate two hex colours; used for gentle AQI-band transitions. */
export const mixColors = (from, to, t) => {
  const a = hexToRgb(from)
  return rgbToHex(hexToRgb(to).map((v, i) => a[i] + (v - a[i]) * t))
}

/**
 * Translate a PM2.5 reading into CrystalizedBall props.
 *
 * The band picks the overall preset; severity (AQI on the 0-500 scale) then
 * scales the energy continuously, so dirtier air looks busier and denser.
 */
export function ballLook(pm25, providedAqi) {
  // Indoor readings are converted from PM2.5; outdoor ones already carry an
  // AQI index from Open-Meteo, so show that same number as the Insights page.
  const supplied = providedAqi == null ? null : Number(providedAqi)
  const aqi = Number.isFinite(supplied) ? supplied : pm25ToAqi(pm25)
  const band = aqiBand(aqi)
  const look = BAND_LOOKS[band]
  // 25 AQI ≈ clean air, 300 ≈ the top of "very unhealthy"; cap beyond that.
  const severity = aqi == null || !Number.isFinite(aqi) ? 0 : clamp((aqi - 25) / 275, 0, 1)
  const add = (base, scale, max) => clamp(base + severity * scale, 0, max)

  const info = categoryFromAqi(aqi)

  return {
    aqi,
    band,
    label: info.label,
    color: liftColor(info.color),
    preset: look.preset,
    strands: look.strands,
    motion: look.motion,
    particleShape: look.particleShape,
    crackle: add(look.crackle, 0.25, 1),
    flares: add(look.flares, 0.2, 1),
    glow: add(look.glow, 0.45, 2),
    sparks: add(look.sparks, 0.25, 1),
    // Quantise so a one-minute change doesn't constantly rebuild the GPU buffer.
    particleCount: Math.round((look.particleCount + severity * 4000) / 500) * 500,
    fill: clamp(look.fill - severity * 0.08, 0.2, 0.9),
    depth: look.depth,
    sway: add(look.sway, 0.15, 1),
    twinkle: add(look.twinkle, 0.15, 1),
    haze: add(look.haze, 0.2, 2),
    speed: add(look.speed, 0.5, 2),
    dustSpeed: add(look.dustSpeed, 0.4, 2),
  }
}
