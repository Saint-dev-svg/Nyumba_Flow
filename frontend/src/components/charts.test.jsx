import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { BarRow, Donut, Sparkline } from './charts.jsx'

describe('charts', () => {
  it('Sparkline renders an accessible polyline', () => {
    render(<Sparkline values={[10, 40, 25]} label="Collections trend" />)
    const svg = screen.getByRole('img', { name: 'Collections trend' })
    expect(svg.querySelector('polyline')).toBeTruthy()
  })

  it('Donut shows percent text and clamps values', () => {
    render(<Donut percent={125} label="Occupancy 9 of 10 units" />)
    expect(screen.getByRole('img', { name: 'Occupancy 9 of 10 units' })).toBeTruthy()
    expect(screen.getByText('100%')).toBeTruthy()
  })

  it('BarRow renders label, fill and value', () => {
    render(<BarRow label="Rent" value={750} max={1000} display="KES 750" />)
    expect(screen.getByText('Rent')).toBeTruthy()
    expect(screen.getByText('KES 750')).toBeTruthy()
  })
})
