import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import TenantPortal from './TenantPortal.jsx'

function jsonResponse(status, body) {
  return { ok: status >= 200 && status < 300, status, json: async () => body }
}

describe('TenantPortal', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
    window.history.pushState({}, '', '/tenant-portal?token=abc123')
  })

  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    window.history.pushState({}, '', '/')
  })

  it('persists token to sessionStorage and strips it from the URL', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path) => {
      if (path.endsWith('/me')) return jsonResponse(200, { tenant: { id: 1, full_name: 'Achieng Otieno' } })
      if (path.endsWith('/balance')) return jsonResponse(200, { open_balance: '15000.00', paybill: { business_shortcode: '600777', account_reference: 'A1' } })
      if (path.endsWith('/receipts')) return jsonResponse(200, { receipts: [] })
      if (path.endsWith('/statement')) return jsonResponse(200, { invoices: [] })
      if (path.endsWith('/maintenance')) return jsonResponse(200, { requests: [] })
      return jsonResponse(404, {})
    }))
    render(<TenantPortal />)
    expect(await screen.findByText(/Hello, Achieng Otieno/)).toBeTruthy()
    expect(window.sessionStorage.getItem('nyumbaflow.tenant_token')).toBe('abc123')
    expect(window.location.search).toBe('')
    expect(screen.getByText(/KES 15,000\.00/)).toBeTruthy()
  })

  it('one failed section does not blank the whole portal', async () => {
    vi.stubGlobal('fetch', vi.fn(async (path) => {
      if (path.endsWith('/me')) return jsonResponse(200, { tenant: { id: 1, full_name: 'Achieng Otieno' } })
      if (path.endsWith('/balance')) return jsonResponse(500, { error: 'boom' })
      if (path.endsWith('/receipts')) return jsonResponse(200, { receipts: [] })
      if (path.endsWith('/statement')) return jsonResponse(200, { invoices: [] })
      if (path.endsWith('/maintenance')) return jsonResponse(200, { requests: [] })
      return jsonResponse(404, {})
    }))
    render(<TenantPortal />)
    expect(await screen.findByText(/Hello, Achieng Otieno/)).toBeTruthy()
    expect(await screen.findByText(/Some sections could not be loaded/)).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
  })
})
