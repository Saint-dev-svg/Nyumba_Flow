import { useId } from 'react'

/**
 * Hand-built SVG charts (Premium P2) — no chart library.
 * All decorative charts carry role="img" + aria-label summaries.
 */

export function Sparkline({ values = [], width = 140, height = 40, label = '' }) {
  const gradientId = useId().replaceAll(':', '')
  const nums = values.map((v) => Number(v) || 0)
  if (nums.length === 0) return null
  const max = Math.max(...nums, 1)
  const min = Math.min(...nums, 0)
  const range = max - min || 1
  const stepX = nums.length > 1 ? width / (nums.length - 1) : width
  const points = nums.map((v, i) => {
    const x = (i * stepX).toFixed(1)
    const y = (height - 4 - ((v - min) / range) * (height - 10)).toFixed(1)
    return `${x},${y}`
  }).join(' ')
  const area = `0,${height} ${points} ${width},${height}`
  return (
    <svg
      className="chart-sparkline"
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      role="img"
      aria-label={label || `Trend: ${nums.join(', ')}`}
      preserveAspectRatio="none"
    >
      <defs>
        <linearGradient id={`spark-${gradientId}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="var(--color-accent)" stopOpacity="0.35" />
          <stop offset="100%" stopColor="var(--color-accent)" stopOpacity="0.02" />
        </linearGradient>
      </defs>
      <polygon points={area} fill={`url(#spark-${gradientId})`} />
      <polyline points={points} fill="none" stroke="var(--color-accent)" strokeWidth="2.5" strokeLinejoin="round" strokeLinecap="round" />
    </svg>
  )
}

export function Donut({ percent, size = 76, strokeWidth = 9, label = '' }) {
  const value = Math.max(0, Math.min(100, Number(percent) || 0))
  const radius = (size - strokeWidth) / 2
  const circumference = 2 * Math.PI * radius
  const dash = (value / 100) * circumference
  return (
    <svg
      className="chart-donut"
      viewBox={`0 0 ${size} ${size}`}
      width={size}
      height={size}
      role="img"
      aria-label={label || `Occupancy ${value}%`}
    >
      <circle cx={size / 2} cy={size / 2} r={radius} fill="none" stroke="var(--color-border)" strokeWidth={strokeWidth} />
      <circle
        cx={size / 2}
        cy={size / 2}
        r={radius}
        fill="none"
        stroke="var(--color-accent)"
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeDasharray={`${dash.toFixed(1)} ${circumference.toFixed(1)}`}
        transform={`rotate(-90 ${size / 2} ${size / 2})`}
      />
      <text x="50%" y="54%" textAnchor="middle" dominantBaseline="middle" className="chart-donut-text">
        {`${Math.round(value)}%`}
      </text>
    </svg>
  )
}

export function BarRow({ label: rowLabel, value, max, display }) {
  const pct = max > 0 ? Math.max(0, Math.min(100, (Number(value) / Number(max)) * 100)) : 0
  return (
    <div className="chart-bar-row">
      <span className="chart-bar-label">{rowLabel}</span>
      <span className="chart-bar-track" role="img" aria-label={`${rowLabel}: ${display ?? value}`}>
        <span className="chart-bar-fill" style={{ width: `${pct}%` }} />
      </span>
      <span className="chart-bar-value">{display ?? value}</span>
    </div>
  )
}
