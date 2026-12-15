import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => cleanup())
import { Alert, Button, Field, StatusPill } from './ui.jsx'

describe('ui primitives', () => {
  it('Button renders variant classes and forwards clicks', () => {
    const onClick = vi.fn()
    render(<Button variant="danger" compact onClick={onClick}>Void</Button>)
    const button = screen.getByRole('button', { name: 'Void' })
    expect(button.className).toContain('ui-btn-danger')
    expect(button.className).toContain('ui-btn-compact')
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalledOnce()
  })

  it('Alert uses alert role only for errors', () => {
    const { rerender } = render(<Alert tone="success">Saved</Alert>)
    expect(screen.getByRole('status')).toHaveTextContent('Saved')
    rerender(<Alert tone="error">Boom</Alert>)
    expect(screen.getByRole('alert')).toHaveTextContent('Boom')
  })

  it('Field associates label, hint and error with the control', () => {
    render(
      <Field label="Amount" error="Too small" hint="KES">
        <input />
      </Field>,
    )
    const input = screen.getByLabelText('Amount')
    expect(input.getAttribute('aria-invalid')).toBe('true')
    expect(input.getAttribute('aria-describedby')).toContain('-error')
    expect(screen.getByRole('alert')).toHaveTextContent('Too small')
  })

  it('StatusPill renders tone class and text', () => {
    render(<StatusPill tone="success">Paid</StatusPill>)
    const pill = screen.getByText('Paid')
    expect(pill.className).toContain('ui-pill-success')
  })
})
