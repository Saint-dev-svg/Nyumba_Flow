import { useCallback, useEffect, useState } from 'react'
import { apiRequest } from './api/client.js'
import { Alert, Button } from './components/ui.jsx'

export default function SubscriptionPage() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [message, setMessage] = useState('')
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [claimRefs, setClaimRefs] = useState({})
  const [reconcileRefs, setReconcileRefs] = useState({})
  const [reconcileNotes, setReconcileNotes] = useState({})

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

  async function act(path, body, successMessage) {
    setBusy(true)
    try {
      await apiRequest(path, { method: 'POST', authenticated: true, body })
      setMessage(successMessage)
      setError('')
      await load()
    } catch (err) {
      setError(err.message || 'Action failed.')
    } finally {
      setBusy(false)
    }
  }

  const sub = data?.subscription
  const instructions = data?.payment_instructions
  const openInvoices = (data?.invoices || []).filter((inv) => inv.status === 'open')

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
          {sub.status === 'past_due' && (
            <Alert tone="error">
              Payment overdue — access is restricted after the grace period. Pay an open invoice to restore access.
            </Alert>
          )}
          {sub.status === 'cancelled' && (
            <Alert tone="warning">This subscription is cancelled. Reactivate to resume.</Alert>
          )}
          {sub.cancel_at_period_end && sub.status !== 'cancelled' && (
            <p>Subscription will cancel at the end of the current period ({sub.current_period_end}).</p>
          )}

          <div>
            <Button variant="primary" compact disabled={busy} onClick={() => act('/api/billing/subscription/invoices/generate', {}, 'Invoice generated for this month.')}>
              Generate this month&apos;s invoice
            </Button>{' '}
            {sub.status === 'cancelled' || sub.cancel_at_period_end ? (
              <button type="button" disabled={busy} onClick={() => act('/api/billing/subscription/reactivate', {}, 'Subscription reactivated.')}>
                Reactivate subscription
              </button>
            ) : (
              <button
                type="button"
                disabled={busy}
                onClick={async () => {
                  if (window.confirm('Cancel at the end of the current period? You keep access until then.')) {
                    await act('/api/billing/subscription/cancel', {}, 'Subscription will cancel at period end.')
                  }
                }}
              >
                Cancel subscription
              </button>
            )}
          </div>

          {instructions?.platform_paybill_shortcode && (
            <section aria-labelledby="pay-instructions-heading">
              <h3 id="pay-instructions-heading">How to pay</h3>
              <p>
                Send the exact invoice amount via M-Pesa PayBill <strong>{instructions.platform_paybill_shortcode}</strong>{' '}
                using the invoice&apos;s payment code (shown below) as the account reference, then claim the payment
                with the M-Pesa transaction code below. Only a Safaricom-verified callback activates your plan.
              </p>
            </section>
          )}

          {openInvoices.length > 0 && (
            <section aria-labelledby="claim-heading">
              <h3 id="claim-heading">Verify a payment</h3>
              <p>Enter the M-Pesa transaction code for the specific invoice. It is checked against Safaricom&apos;s callback — a typed reference alone never activates anything.</p>
              {openInvoices.map((inv) => (
                <div key={inv.id}>
                  <p>
                    Invoice {inv.id} ({inv.period_start} to {inv.period_end}, KES {inv.amount_due})
                    {inv.payment_code && <> — code <strong>{inv.payment_code}</strong></>}
                  </p>
                  <label>Transaction code{' '}
                    <input
                      aria-label={`M-Pesa transaction code for invoice ${inv.id}`}
                      value={claimRefs[inv.id] || ''}
                      onChange={(e) => setClaimRefs((current) => ({ ...current, [inv.id]: e.target.value }))}
                      placeholder="e.g. QK123ABC"
                    />
                  </label>{' '}
                  <button
                    type="button"
                    disabled={busy || !(claimRefs[inv.id] || '').trim()}
                    onClick={() => act(
                      `/api/billing/subscription/invoices/${inv.id}/pay`,
                      { reference: (claimRefs[inv.id] || '').trim() },
                      'Payment verified and recorded.',
                    )}
                  >
                    Claim verified payment
                  </button>{' '}
                  <details>
                    <summary>Manual reconciliation for invoice {inv.id}</summary>
                    <p>For pilot operations only: records a payment without Daraja verification. It will be labelled “Manually reconciled — not Daraja verified”.</p>
                    <label>Reference{' '}
                      <input aria-label={`Manual reconciliation reference for invoice ${inv.id}`}
                        value={reconcileRefs[inv.id] || ''}
                        onChange={(e) => setReconcileRefs((current) => ({ ...current, [inv.id]: e.target.value }))} />
                    </label>{' '}
                    <label>Note{' '}
                      <input aria-label={`Reconciliation note for invoice ${inv.id}`}
                        value={reconcileNotes[inv.id] || ''}
                        onChange={(e) => setReconcileNotes((current) => ({ ...current, [inv.id]: e.target.value }))} />
                    </label>{' '}
                    <button
                      type="button"
                      disabled={busy || !(reconcileRefs[inv.id] || '').trim()}
                      onClick={async () => {
                        await act(
                          `/api/billing/subscription/invoices/${inv.id}/reconcile`,
                          { amount: inv.amount_due, reference: (reconcileRefs[inv.id] || '').trim(), note: (reconcileNotes[inv.id] || '').trim() || undefined },
                          'Manually reconciled (not Daraja verified).',
                        )
                        setReconcileRefs((current) => ({ ...current, [inv.id]: '' }))
                        setReconcileNotes((current) => ({ ...current, [inv.id]: '' }))
                      }}
                    >
                      Record manual reconciliation
                    </button>
                  </details>
                </div>
              ))}
            </section>
          )}

          <h3>Payment history</h3>
          {(data.invoices || []).length === 0 && <p>No subscription invoices yet.</p>}
          {(data.invoices || []).map((inv) => (
            <p key={inv.id}>
              {inv.period_start} to {inv.period_end}: KES {inv.amount_due} ({inv.status})
              {inv.payment_code && <> · Payment code <strong>{inv.payment_code}</strong></>}
              {inv.status === 'paid' && inv.payment_verified && <> · <strong>Daraja verified</strong> ({inv.reference})</>}
              {inv.status === 'paid' && !inv.payment_verified && <> · <strong>Manually reconciled — not Daraja verified</strong> ({inv.reference})</>}
              {inv.paid_at && <> · Paid {inv.paid_at}</>}
            </p>
          ))}
        </>
      )}
    </section>
  )
}
