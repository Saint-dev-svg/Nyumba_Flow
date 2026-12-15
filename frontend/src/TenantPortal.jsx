import { useEffect, useState } from 'react'

function tenantRequest(path, token) {
  return fetch(path, { headers: { 'X-Tenant-Token': token } }).then(async (res) => {
    const body = await res.json().catch(() => null)
    if (!res.ok) throw new Error(body?.error || `Request failed (${res.status})`)
    return body
  })
}

export default function TenantPortal() {
  const [token] = useState(() => new URLSearchParams(window.location.search).get('token') || '')
  const [state, setState] = useState(() => token ? { loading: true, error: '', me: null, balance: null, receipts: [], invoices: [], requests: [] } : { loading: false, error: 'No portal token in this link.', me: null, balance: null, receipts: [], invoices: [], requests: [] })
  const [maintTitle, setMaintTitle] = useState('')
  const [maintError, setMaintError] = useState('')
  const [maintBusy, setMaintBusy] = useState(false)

  useEffect(() => {
    if (!token) return
    // Remove the token from the URL bar/history after reading it once.
    window.history.replaceState({}, '', window.location.pathname)
    let current = true
    Promise.all([
      tenantRequest('/api/tenant-portal/me', token),
      tenantRequest('/api/tenant-portal/balance', token),
      tenantRequest('/api/tenant-portal/receipts', token),
      tenantRequest('/api/tenant-portal/statement', token),
      tenantRequest('/api/tenant-portal/maintenance', token),
    ])
      .then(([me, balance, receipts, statement, maintenance]) => {
        if (current) setState({ loading: false, error: '', me: me.tenant, balance, receipts: receipts.receipts || [], invoices: statement.invoices || [], requests: maintenance.requests || [] })
      })
      .catch((error) => {
        if (current) setState({ loading: false, error: error.message, me: null, balance: null, receipts: [], invoices: [], requests: [] })
      })
    return () => { current = false }
  }, [token])

  return (
    <main style={{ maxWidth: 720, margin: '2rem auto', padding: '0 1rem', fontFamily: 'system-ui, sans-serif' }}>
      <h1>NyumbaFlow Tenant Portal</h1>
      {state.loading && <p role="status">Loading…</p>}
      {state.error && <p role="alert">{state.error}</p>}
      {state.me && (
        <>
          <p>Hello, {state.me.full_name}</p>
          <section aria-labelledby="balance-heading">
            <h2 id="balance-heading">Balance due</h2>
            <p><strong>KES {state.balance?.open_balance}</strong></p>
            {state.balance?.paybill?.business_shortcode ? (
              <p>
                Pay via M-Pesa PayBill <strong>{state.balance.paybill.business_shortcode}</strong>,
                account reference <strong>{state.balance.paybill.account_reference}</strong>.
              </p>
            ) : <p>Contact your landlord for payment details.</p>}
          </section>
          <section aria-labelledby="invoices-heading">
            <h2 id="invoices-heading">Invoices</h2>
            {state.invoices.length === 0 ? <p>No invoices yet.</p> : (
              <ul>
                {state.invoices.map((inv) => (
                  <li key={inv.invoice_id}>
                    {inv.purpose} {inv.period_start} to {inv.period_end} — billed KES {inv.billed}, paid KES {inv.paid}, balance KES {inv.balance} (due {inv.due_date})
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
                    KES {r.amount} — {r.receipt?.receipt_number || 'no receipt'} ({new Date(r.received_at).toLocaleDateString('en-KE')})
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
