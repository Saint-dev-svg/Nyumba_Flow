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
  const [state, setState] = useState(() => token ? { loading: true, error: '', me: null, balance: null, receipts: [] } : { loading: false, error: 'No portal token in this link.', me: null, balance: null, receipts: [] })

  useEffect(() => {
    if (!token) return
    let current = true
    Promise.all([
      tenantRequest('/api/tenant-portal/me', token),
      tenantRequest('/api/tenant-portal/balance', token),
      tenantRequest('/api/tenant-portal/receipts', token),
    ])
      .then(([me, balance, receipts]) => {
        if (current) setState({ loading: false, error: '', me: me.tenant, balance, receipts: receipts.receipts || [] })
      })
      .catch((error) => {
        if (current) setState({ loading: false, error: error.message, me: null, balance: null, receipts: [] })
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
