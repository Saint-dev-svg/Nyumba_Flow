import { useCallback, useEffect, useState } from 'react'
import { apiRequest } from './api/client.js'

export default function SubscriptionPage() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')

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
      .then((result) => { if (current) setData(result) })
      .catch((err) => { if (current) setError(err.message || 'Could not load subscription.') })
    return () => { current = false }
  }, [])

  async function generate() {
    try {
      await apiRequest('/api/billing/subscription/invoices/generate', {
        method: 'POST', authenticated: true, body: {},
      })
      setMessage('Invoice generated for this month.')
      await load()
    } catch (err) {
      setError(err.message || 'Could not generate invoice.')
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
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
      {sub && (
        <>
          <p>
            Status: <strong>{sub.status}</strong> · KES {sub.price_per_unit}/unit/month ·{' '}
            {sub.billable_units} billable unit(s)
          </p>
          <button type="button" onClick={generate}>Generate this month&apos;s invoice</button>
          <h3>Invoices</h3>
          {(data.invoices || []).map((inv) => (
            <p key={inv.id}>
              {inv.period_start} to {inv.period_end}: KES {inv.amount_due} ({inv.status})
              {inv.status === 'open' && ' — pay via the NyumbaFlow PayBill and record the M-Pesa reference with support to mark paid.'}
            </p>
          ))}
        </>
      )}
    </section>
  )
}
