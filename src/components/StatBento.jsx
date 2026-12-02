import MagicBento from './MagicBento'
import './MagicBento.css'
import { smoothPath } from '../lib/format'

// MagicBento's stock theme is warm charcoal; remap it onto the AQ night palette.
const AQ_THEME = {
  '--mb-surface': 'linear-gradient(180deg, rgba(20,33,59,.74) 0%, rgba(12,20,38,.76) 100%)',
  '--mb-edge': 'rgba(112,146,202,.22)',
  '--mb-highlight': 'rgba(255,255,255,.07)',
  '--mb-shadow': '0 18px 48px rgba(0,0,0,.3)',
  '--mb-tile': 'linear-gradient(180deg, rgba(26,42,74,.92), rgba(16,26,48,.92))',
  '--mb-tile-edge': 'rgba(112,146,202,.18)',
  '--mb-tile-highlight': 'rgba(255,255,255,.08)',
  '--mb-tile-shadow': '0 4px 10px rgba(0,0,0,.25)',
  '--mb-well': 'rgba(8,13,24,.45)',
  '--mb-well-edge': 'rgba(112,146,202,.12)',
  '--mb-ink': '#e8efff',
  '--mb-muted': 'rgba(139,155,189,.9)',
  '--mb-faint': 'rgba(100,115,145,.8)',
  '--mb-line': 'rgba(112,146,202,.18)',
  '--mb-secondary': '#a1a1aa',
  '--mb-secondary-ink': '#0b1324',
  '--mb-cursor-stroke': '#0b1324',
  '--mb-ring': 'rgba(11,19,36,.9)',
  '--mb-focus': 'rgba(56,189,248,.6)',
}

function Sparkline({ data, color }) {
  if (!data || data.length < 2) return null
  const W = 200
  const H = 38
  const P = 3
  const min = Math.min(...data)
  const max = Math.max(...data)
  const span = Math.max(1, max - min)
  const points = data.map((v, i) => ({
    x: P + (i / (data.length - 1)) * (W - 2 * P),
    y: H - P - ((v - min) / span) * (H - 2 * P),
  }))
  return (
    <svg className="bento-stat__spark" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden="true">
      <path d={smoothPath(points)} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" />
    </svg>
  )
}

/** Stat tiles rendered as interactive React Bits bento cards. */
export default function StatBento({ stats, columns = 4, rowHeight = 108, glowColor = '#38bdf8', className = '' }) {
  const items = stats.map((stat) => ({
    id: stat.label,
    label: stat.label,
    colSpan: stat.colSpan,
    rowSpan: stat.rowSpan,
    content: (
      <div className={`bento-stat${stat.large ? ' bento-stat--large' : ''}${stat.compact ? ' bento-stat--compact' : ''}`}>
        <div className="bento-stat__head">
          {stat.icon}
          <span>{stat.label}</span>
        </div>
        <div className="bento-stat__value" style={stat.color ? { color: stat.color } : undefined}>
          {stat.value}
          {stat.unit && <small>{stat.unit}</small>}
        </div>
        {stat.note && <div className="bento-stat__note">{stat.note}</div>}
        {stat.spark && <Sparkline data={stat.spark} color={stat.color || glowColor} />}
        {stat.extra && <div className="bento-stat__extra">{stat.extra}</div>}
      </div>
    ),
  }))

  return (
    <MagicBento
      items={items}
      columns={columns}
      rowHeight={rowHeight}
      gap={12}
      radius={18}
      theme="dark"
      glowColor={glowColor}
      enableBorderGlow
      enableSpotlight
      spotlightRadius={170}
      enableStars={false}
      enableTilt={false}
      enableMagnetism={false}
      clickEffect
      intro
      className={`stats-bento ${className}`.trim()}
      style={AQ_THEME}
    />
  )
}
