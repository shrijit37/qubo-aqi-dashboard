import { useMemo, useState } from 'react'
import { smoothPath } from '../lib/format'

const W = 1000
const L = 44
const R = 16
const T = 14
const B = 30

/** Small reusable SVG line chart with grid, crosshair and a React-driven tooltip. */
export default function LineChart({
  series,
  domain,
  yMax = 100,
  height = 270,
  gradientId = 'seriesFade',
  tooltip,
  ariaLabel = 'PM2.5 chart',
  yMinRight = 0,
  yMaxRight = 100,
  rightLabel = '',
  markers = [],
}) {
  const [hover, setHover] = useState(null)
  const H = height
  const hasRightAxis = series.some((s) => s.axis === 'right')
  const plotRight = hasRightAxis ? 48 : R
  const iw = W - L - plotRight
  const ih = H - T - B
  const [t0, t1] = domain
  const span = Math.max(1, t1 - t0)

  const rendered = useMemo(() => series.map((s) => ({
    ...s,
    points: s.data.map((d) => ({
      ...d,
      x: L + ((d.t - t0) / span) * iw,
      y: s.axis === 'right'
        ? T + ih - ((d.v - yMinRight) / (yMaxRight - yMinRight)) * ih
        : T + ih - (d.v / yMax) * ih,
    })),
  })), [series, t0, span, iw, yMax, yMinRight, yMaxRight, ih])

  // Keep every marker line, but only label those far enough apart to read.
  const visibleMarkers = useMemo(() => {
    const minGap = (54 / iw) * span // ~54 viewBox units for the "SUNSET" text
    let lastLabelX = -Infinity
    return markers
      .filter((m) => m.t >= t0 && m.t <= t1)
      .map((m) => {
        const x = L + ((m.t - t0) / span) * iw
        const showLabel = x - lastLabelX >= minGap
        if (showLabel) lastLabelX = x
        return { ...m, x, showLabel }
      })
  }, [markers, t0, span, iw])

  const handleMove = (event) => {
    const rect = event.currentTarget.getBoundingClientRect()
    const px = ((event.clientX - rect.left) / rect.width) * W
    const bySeries = {}
    let anchor = null
    for (const s of rendered) {
      let best = null
      let dist = Infinity
      for (const p of s.points) {
        const d = Math.abs(p.x - px)
        if (d < dist) { dist = d; best = p }
      }
      bySeries[s.name] = best
      if (!anchor && best) anchor = best
    }
    if (!anchor) return
    setHover({ x: anchor.x, y: anchor.y, bySeries })
  }

  const yTicks = []
  for (let v = 0; v <= yMax; v += 50) yTicks.push(v)
  const xTicks = [t0, (t0 + t1) / 2, t1]

  return (
    <div className="plot">
      <svg
        viewBox={`0 0 ${W} ${H}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={ariaLabel}
        onMouseMove={handleMove}
        onMouseLeave={() => setHover(null)}
      >
        <defs>
          <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={series[0]?.color || '#38bdf8'} stopOpacity=".3" />
            <stop offset="100%" stopColor={series[0]?.color || '#38bdf8'} stopOpacity="0" />
          </linearGradient>
        </defs>

        {yTicks.map((v) => {
          const gy = T + ih - (v / yMax) * ih
          return (
            <g key={v}>
              <line className="gridline" x1={L} y1={gy} x2={W - plotRight} y2={gy} />
              <text className="axis" x={L - 9} y={gy + 4} textAnchor="end">{v}</text>
            </g>
          )
        })}
        {/* Right-axis labels use the exact mapping the right-side series use:
            the top of the plot is yMaxRight, the bottom is yMinRight. */}
        {hasRightAxis && [
          { value: yMaxRight, y: T },
          { value: (yMinRight + yMaxRight) / 2, y: T + ih / 2 },
          { value: yMinRight, y: T + ih },
        ].map((tick) => (
          <text
            key={`right-${tick.value}`}
            className="axis right-axis"
            x={W - plotRight + 6}
            y={tick.y + 4}
          >
            {Math.round(tick.value)}{rightLabel ? ` ${rightLabel}` : ''}
          </text>
        ))}

        {visibleMarkers.map((m) => (
          <g key={`${m.label}-${m.t}`}>
            <line x1={m.x} y1={T} x2={m.x} y2={T + ih} stroke="#fbbf24" strokeWidth="1.2" strokeDasharray="3 4" opacity=".7" />
            {m.showLabel && (
              <text className="axis marker-label" x={m.x + 4} y={T + 11} fill="#fbbf24">{m.label}</text>
            )}
          </g>
        ))}

        {xTicks.map((t, i) => (
          <text
            key={t}
            className="axis"
            x={i === 0 ? L : i === 1 ? (L + W - plotRight) / 2 : W - plotRight}
            y={H - 5}
            textAnchor={i === 0 ? 'start' : i === 1 ? 'middle' : 'end'}
          >
            {new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}
          </text>
        ))}

        {rendered[0]?.points.length > 0 && (
          <path
            d={`${smoothPath(rendered[0].points)} L ${rendered[0].points.at(-1).x.toFixed(1)} ${T + ih} L ${rendered[0].points[0].x.toFixed(1)} ${T + ih} Z`}
            fill={`url(#${gradientId})`}
          />
        )}

        {rendered.map((s) => (
          <path
            key={s.name}
            d={smoothPath(s.points)}
            fill="none"
            stroke={s.color}
            strokeWidth={s.width || 2.6}
            strokeDasharray={s.dashed ? '6 5' : undefined}
            strokeLinejoin="round"
            strokeLinecap="round"
            opacity={s.opacity ?? 1}
          />
        ))}

        {rendered.map((s) => s.points.length <= 140 && (
          <g key={`${s.name}-dots`}>
            {s.points.map((p) => (
              <circle
                key={p.t}
                cx={p.x} cy={p.y} r="3.2"
                fill="#101a30" stroke={s.color} strokeWidth="2"
              />
            ))}
          </g>
        ))}

        {hover && (
          <line x1={hover.x} y1={T} x2={hover.x} y2={T + ih} stroke="#8b9bbd" strokeWidth="1" strokeDasharray="4 4" opacity=".55" />
        )}
      </svg>
      {hover && tooltip && (
        <div className="tooltip" style={{ left: `${(hover.x / W) * 100}%`, top: `${(hover.y / H) * 100}%`, opacity: 1 }}>
          {tooltip(hover)}
        </div>
      )}
    </div>
  )
}
