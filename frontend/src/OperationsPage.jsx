import { useCallback, useEffect, useState } from 'react'
import { apiRequest, getAccessToken } from './api/client.js'

async function downloadCsv(path, filename) {
  const res = await fetch(path, { headers: { Authorization: `Bearer ${getAccessToken()}` } })
  if (!res.ok) throw new Error(`Export failed (${res.status})`)
  const blob = await res.blob()
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.click()
  URL.revokeObjectURL(url)
}

export default function OperationsPage() {
  const [data, setData] = useState({ deposits: [], expenses: [], requests: [], vacancies: [] })
  const [error, setError] = useState('')

  const fetchAll = useCallback(async () => {
    const [deposits, expenses, maintenance, vacancies] = await Promise.all([
      apiRequest('/api/operations/deposits', { authenticated: true }),
      apiRequest('/api/operations/expenses', { authenticated: true }),
      apiRequest('/api/operations/maintenance', { authenticated: true }),
      apiRequest('/api/operations/vacancies', { authenticated: true }),
    ])
    return {
      deposits: deposits.deposits || [], expenses: expenses.expenses || [],
      requests: maintenance.requests || [], vacancies: vacancies.vacancies || [],
    }
  }, [])

  const load = useCallback(async () => {
    try {
      setData(await fetchAll())
      setError('')
    } catch (err) {
      setError(err.message || 'Could not load operations data.')
    }
  }, [fetchAll])

  useEffect(() => {
    let current = true
    fetchAll()
      .then((result) => { if (current) setData(result) })
      .catch((err) => { if (current) setError(err.message || 'Could not load operations data.') })
    return () => { current = false }
  }, [fetchAll])

  async function act(path, body) {
    try {
      await apiRequest(path, { method: 'PATCH', authenticated: true, body })
      await load()
    } catch (err) {
      setError(err.message || 'Action failed.')
    }
  }

  return (
    <section className="management-page" aria-labelledby="operations-heading">
      <div className="management-page-heading">
        <div>
          <p className="eyebrow">Day to day</p>
          <h2 id="operations-heading">Operations</h2>
        </div>
      </div>
      {error && <p role="alert">{error}</p>}

      <section aria-labelledby="vacancies-heading">
        <h3 id="vacancies-heading">Vacancies ({data.vacancies.length})</h3>
        {data.vacancies.map((v) => (
          <p key={v.unit_id}>{v.property_name} — Unit {v.unit_number} — KES {v.monthly_rent}/month</p>
        ))}
      </section>

      <section aria-labelledby="deposits-heading">
        <h3 id="deposits-heading">Deposits</h3>
        {data.deposits.map((d) => (
          <p key={d.id}>
            Lease {d.lease_id}: KES {d.amount} ({d.status}){' '}
            {d.status === 'held' && (
              <>
                <button type="button" onClick={() => act(`/api/operations/deposits/${d.id}`, { status: 'applied' })}>Apply</button>{' '}
                <button type="button" onClick={() => act(`/api/operations/deposits/${d.id}`, { status: 'refunded' })}>Refund</button>
              </>
            )}
          </p>
        ))}
      </section>

      <section aria-labelledby="maintenance-heading">
        <h3 id="maintenance-heading">Maintenance</h3>
        {data.requests.map((r) => (
          <p key={r.id}>
            {r.title} ({r.priority}, {r.status}){' '}
            {r.status !== 'done' && (
              <button type="button" onClick={() => act(`/api/operations/maintenance/${r.id}`, { status: 'done' })}>Mark done</button>
            )}
          </p>
        ))}
      </section>

      <section aria-labelledby="expenses-heading">
        <h3 id="expenses-heading">Expenses</h3>
        {data.expenses.map((e) => (
          <p key={e.id}>{e.incurred_on} — {e.category}: KES {e.amount} {e.description || ''}</p>
        ))}
      </section>

      <section aria-labelledby="exports-heading">
        <h3 id="exports-heading">Exports</h3>
        <p>
          <button type="button" onClick={() => downloadCsv('/api/operations/exports/invoices.csv', 'invoices.csv').catch((e) => setError(e.message))}>Invoices CSV</button>
          {' '}
          <button type="button" onClick={() => downloadCsv('/api/operations/exports/payments.csv', 'payments.csv').catch((e) => setError(e.message))}>Payments CSV</button>
        </p>
      </section>
    </section>
  )
}
