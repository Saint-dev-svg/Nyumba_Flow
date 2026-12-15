import { useCallback, useEffect, useState } from 'react'
import { apiRequest } from './api/client.js'

export default function SubscriptionPage() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [payReference, setPayReference] = useState('')

  const load = useCallback(async () => {
    try {
      setData(await apiRequest('/api/billing/subscription', { authenticated: true }))
      setError('')
    } catch (err) {
      setError(err.message || 'Could not load subscription.')
    }
  }, [])

  useEffect(() => {
    let current = true
    apiRequest('/api/billing/subscription', { authenticated: true })
      .then((result) => { if (current) { setData(result); setLoading(false) } })
      .catch((err) => { if (current) { setError(err.message || 'Could not load subscription.'); setLoading(false) } })
    return () => { current = false }
  }, [])

  async function payInvoice(inv) {
    setBusy(true)
    try {
      await apiRequest(`/api/billing/subscription/invoices/${inv.id}/pay`, {
        method: 'POST', authenticated: true,
        body: { amount: inv.amount_due, reference: payReference.trim() || undefined },
      })
      setMessage('Payment recorded.')
      setPayReference('')
      await load()
    } catch (err) {
      setError(err.message || 'Could not record payment.')
    } finally {
      setBusy(false)
    }
  }

  async function generate() {
    setBusy(true)
    try {
      await apiRequest('/api/billing/subscription/invoices/generate', {
        method: 'POST', authenticated: true, body: {},
      })
      setMessage('Invoice generated for this month.')
      await load()
    } catch (err) {
      setError(err.message || 'Could not generate invoice.')
    } finally {
      setBusy(false)
    }
  }

  const sub = data?.subscription

  return (
    <section className="management-page" aria-labelledby="subscription-heading">
      <div className="management-page-heading">
        <div>
          <p className="eyebrow">NyumbaFlow plan</p>
          <h2 id="subscription-heading">Subscription</h2>
        </div>
      </div>
      {loading && <p role="status">Loading subscription…</p>}
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {sub && (
        <>
          <p>
            Status: <strong>{sub.status}</strong> · KES {sub.price_per_unit}/unit/month ·{' '}
            {sub.billable_units} billable unit(s)
          </p>
          <button type="button" onClick={generate} disabled={busy}>Generate this month&apos;s invoice</button>
          <h3>Invoices</h3>
          {(data.invoices || []).length === 0 && <p>No subscription invoices yet.</p>}
          {(data.invoices || []).map((inv) => (
            <p key={inv.id}>
              {inv.period_start} to {inv.period_end}: KES {inv.amount_due} ({inv.status})
              {inv.status === 'open' && (
                <>
                  {' — after paying via the NyumbaFlow PayBill, record the M-Pesa reference: '}
                  <input
                    aria-label={`Payment reference for invoice ${inv.id}`}
                    value={payReference}
                    onChange={(e) => setPayReference(e.target.value)}
                    placeholder="M-Pesa reference"
                  />{' '}
                  <button type="button" disabled={busy} onClick={() => payInvoice(inv)}>Record payment</button>
                </>
              )}
            </p>
          ))}
        </>
      )}
    </section>
  )
}
