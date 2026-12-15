import { useEffect, useState } from 'react'
import { formatKes } from './lib/money.js'

const TENANT_TOKEN_KEY = 'nyumbaflow.tenant_token'

function tenantRequest(path, token) {
  return fetch(path, { headers: { 'X-Tenant-Token': token } }).then(async (res) => {
    const body = await res.json().catch(() => null)
    if (!res.ok) throw new Error(body?.error || `Request failed (${res.status})`)
    return body
  })
}

export default function TenantPortal() {
  const [token] = useState(() => {
    const fromUrl = new URLSearchParams(window.location.search).get('token')
    if (fromUrl) return fromUrl
    try { return window.sessionStorage.getItem(TENANT_TOKEN_KEY) || '' } catch { return '' }
  })
  const [retryCount, setRetryCount] = useState(0)
  const [copiedKey, setCopiedKey] = useState('')
  const [partialError, setPartialError] = useState('')
  const [state, setState] = useState(() => token ? { loading: true, error: '', me: null, balance: null, receipts: [], invoices: [], requests: [] } : { loading: false, error: 'No portal token in this link.', me: null, balance: null, receipts: [], invoices: [], requests: [] })
  const [maintTitle, setMaintTitle] = useState('')
  const [maintError, setMaintError] = useState('')
  const [maintBusy, setMaintBusy] = useState(false)

  useEffect(() => {
    if (!token) return
    // Persist for reload-safety, then remove the token from URL/history.
    try { window.sessionStorage.setItem(TENANT_TOKEN_KEY, token) } catch { /* reload will need the link again */ }
    if (new URLSearchParams(window.location.search).get('token')) {
      window.history.replaceState({}, '', window.location.pathname)
    }
    let current = true
    Promise.allSettled([
      tenantRequest('/api/tenant-portal/me', token),
      tenantRequest('/api/tenant-portal/balance', token),
      tenantRequest('/api/tenant-portal/receipts', token),
      tenantRequest('/api/tenant-portal/statement', token),
      tenantRequest('/api/tenant-portal/maintenance', token),
    ]).then((results) => {
      if (!current) return
      const [meR, balanceR, receiptsR, statementR, maintenanceR] = results
      if (meR.status === 'rejected') {
        try { window.sessionStorage.removeItem(TENANT_TOKEN_KEY) } catch { /* best effort */ }
        setState({ loading: false, error: meR.reason.message, me: null, balance: null, receipts: [], invoices: [], requests: [] })
        return
      }
      const failed = results.slice(1).some((r) => r.status === 'rejected')
      setPartialError(failed ? 'Some sections could not be loaded. ' : '')
      setState({
        loading: false,
        error: '',
        me: meR.value.tenant,
        balance: balanceR.status === 'fulfilled' ? balanceR.value : null,
        receipts: receiptsR.status === 'fulfilled' ? (receiptsR.value.receipts || []) : [],
        invoices: statementR.status === 'fulfilled' ? (statementR.value.invoices || []) : [],
        requests: maintenanceR.status === 'fulfilled' ? (maintenanceR.value.requests || []) : [],
      })
    })
    return () => { current = false }
  }, [token, retryCount])

  return (
    <main className="tenant-portal">
      <h1>NyumbaFlow Tenant Portal</h1>
      {state.loading && <p role="status">Loading…</p>}
      {state.error && <p role="alert">{state.error}</p>}
      {partialError && (
        <p role="status">
          {partialError}
          <button type="button" className="text-button" onClick={() => setRetryCount((c) => c + 1)}>Retry</button>
        </p>
      )}
      {state.me && (
        <>
          <p>Hello, {state.me.full_name}</p>
          <section aria-labelledby="balance-heading">
            <h2 id="balance-heading">Balance due</h2>
            <p><strong>{formatKes(state.balance?.open_balance ?? 0)}</strong></p>
            {state.balance?.paybill?.business_shortcode ? (
              <p>
                Pay via M-Pesa PayBill <strong>{state.balance.paybill.business_shortcode}</strong>{' '}
                <button
                  type="button"
                  className="text-button"
                  onClick={async () => { try { await navigator.clipboard.writeText(state.balance.paybill.business_shortcode); setCopiedKey('shortcode') } catch { /* clipboard unavailable */ } }}
                >
                  {copiedKey === 'shortcode' ? 'Copied' : 'Copy'}
                </button>
                , account reference <strong>{state.balance.paybill.account_reference}</strong>{' '}
                <button
                  type="button"
                  className="text-button"
                  onClick={async () => { try { await navigator.clipboard.writeText(state.balance.paybill.account_reference); setCopiedKey('reference') } catch { /* clipboard unavailable */ } }}
                >
                  {copiedKey === 'reference' ? 'Copied' : 'Copy'}
                </button>.
              </p>
            ) : <p>Contact your landlord for payment details.</p>}
          </section>
          <section aria-labelledby="invoices-heading">
            <h2 id="invoices-heading">Invoices</h2>
            {state.invoices.length === 0 ? <p>No invoices yet.</p> : (
              <ul>
                {state.invoices.map((inv) => (
                  <li key={inv.invoice_id}>
                    {inv.purpose} {inv.period_start} to {inv.period_end} — billed {formatKes(inv.billed)}, paid {formatKes(inv.paid)}, balance {formatKes(inv.balance)} (due {inv.due_date})
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section aria-labelledby="maintenance-heading">
            <h2 id="maintenance-heading">Maintenance requests</h2>
            <form
              onSubmit={async (event) => {
                event.preventDefault()
                setMaintBusy(true)
                setMaintError('')
                try {
                  const res = await fetch('/api/tenant-portal/maintenance', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Tenant-Token': token },
                    body: JSON.stringify({ title: maintTitle }),
                  })
                  const body = await res.json().catch(() => null)
                  if (!res.ok) throw new Error(body?.error || 'Could not submit request.')
                  setMaintTitle('')
                  const refreshed = await tenantRequest('/api/tenant-portal/maintenance', token)
                  setState((prev) => ({ ...prev, requests: refreshed.requests || [] }))
                } catch (err) {
                  setMaintError(err.message)
                } finally {
                  setMaintBusy(false)
                }
              }}
            >
              <label htmlFor="maint-title">New request</label>{' '}
              <input id="maint-title" value={maintTitle} onChange={(e) => setMaintTitle(e.target.value)} required maxLength={150} />
              <button type="submit" disabled={maintBusy || !maintTitle.trim()}>Submit</button>
              {maintError && <p role="alert">{maintError}</p>}
            </form>
            {state.requests.length === 0 ? <p>No maintenance requests yet.</p> : (
              <ul>
                {state.requests.map((r) => (
                  <li key={r.id}>{r.title} — {r.status} ({r.priority})</li>
                ))}
              </ul>
            )}
          </section>
          <section aria-labelledby="receipts-heading">
            <h2 id="receipts-heading">Receipts</h2>
            {state.receipts.length === 0 ? <p>No payments yet.</p> : (
              <ul>
                {state.receipts.map((r) => (
                  <li key={r.payment_id}>
                    {formatKes(r.amount)} — {r.receipt?.receipt_number || 'no receipt'} ({new Date(r.received_at).toLocaleDateString('en-KE')})
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </main>
  )
}
