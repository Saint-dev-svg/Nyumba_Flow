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
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

const EXPENSE_CATEGORIES = [
  'repairs', 'maintenance', 'utilities', 'insurance', 'rates_and_taxes',
  'cleaning', 'security', 'management', 'legal', 'other',
]

export default function OperationsPage() {
  const [data, setData] = useState({
    deposits: [], expenses: [], requests: [], vacancies: [], properties: [], leases: [],
  })
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState('')
  const [expForm, setExpForm] = useState({ property_id: '', category: 'repairs', amount: '', incurred_on: '', paid_on: '', description: '' })
  const [maintForm, setMaintForm] = useState({ property_id: '', title: '', priority: 'normal' })
  const [depForm, setDepForm] = useState({ lease_id: '', amount: '' })

  const fetchAll = useCallback(async () => {
    const [deposits, expenses, maintenance, vacancies, properties, leases] = await Promise.all([
      apiRequest('/api/operations/deposits', { authenticated: true }),
      apiRequest('/api/operations/expenses', { authenticated: true }),
      apiRequest('/api/operations/maintenance', { authenticated: true }),
      apiRequest('/api/operations/vacancies', { authenticated: true }),
      apiRequest('/api/properties', { authenticated: true }),
      apiRequest('/api/leases', { authenticated: true }),
    ])
    return {
      deposits: deposits.deposits || [], expenses: expenses.expenses || [],
      requests: maintenance.requests || [], vacancies: vacancies.vacancies || [],
      properties: properties.properties || [], leases: leases.leases || [],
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
      .then((result) => { if (current) { setData(result); setLoading(false) } })
      .catch((err) => { if (current) { setError(err.message || 'Could not load operations data.'); setLoading(false) } })
    return () => { current = false }
  }, [fetchAll])

  async function act(path, body) {
    setBusy(path)
    try {
      await apiRequest(path, { method: 'PATCH', authenticated: true, body })
      await load()
    } catch (err) {
      setError(err.message || 'Action failed.')
    } finally {
      setBusy('')
    }
  }

  async function create(path, body, reset) {
    setBusy(path)
    try {
      await apiRequest(path, { method: 'POST', authenticated: true, body })
      reset()
      await load()
    } catch (err) {
      setError(err.message || 'Could not save.')
    } finally {
      setBusy('')
    }
  }

  const propertyOptions = data.properties.map((p) => (
    <option key={p.id} value={p.id}>{p.name}</option>
  ))

  return (
    <section className="management-page" aria-labelledby="operations-heading">
      <div className="management-page-heading">
        <div>
          <p className="eyebrow">Day to day</p>
          <h2 id="operations-heading">Operations</h2>
        </div>
        <button type="button" className="secondary-button compact-button" onClick={load} disabled={loading}>Refresh</button>
      </div>
      {error && <p role="alert">{error}</p>}
      {loading && <p role="status">Loading operations…</p>}

      <section aria-labelledby="vacancies-heading">
        <h3 id="vacancies-heading">Vacancies ({data.vacancies.length})</h3>
        {!loading && data.vacancies.length === 0 && <p>No vacant units.</p>}
        {data.vacancies.map((v) => (
          <p key={v.unit_id}>{v.property_name} — Unit {v.unit_number} — KES {v.monthly_rent}/month</p>
        ))}
      </section>

      <section aria-labelledby="expenses-heading">
        <h3 id="expenses-heading">Expenses</h3>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            create('/api/operations/expenses', {
              property_id: Number(expForm.property_id), category: expForm.category,
              amount: expForm.amount, incurred_on: expForm.incurred_on,
              ...(expForm.paid_on ? { paid_on: expForm.paid_on } : {}),
              description: expForm.description || null,
            }, () => setExpForm({ property_id: '', category: 'repairs', amount: '', incurred_on: '', paid_on: '', description: '' }))
          }}
        >
          <label>Property{' '}
            <select required value={expForm.property_id} onChange={(e) => setExpForm({ ...expForm, property_id: e.target.value })}>
              <option value="">Select…</option>{propertyOptions}
            </select>
          </label>{' '}
          <label>Category{' '}
            <select value={expForm.category} onChange={(e) => setExpForm({ ...expForm, category: e.target.value })}>
              {EXPENSE_CATEGORIES.map((c) => <option key={c} value={c}>{c}</option>)}
            </select>
          </label>{' '}
          <label>Amount KES{' '}
            <input required inputMode="decimal" value={expForm.amount} onChange={(e) => setExpForm({ ...expForm, amount: e.target.value })} />
          </label>{' '}
          <label>Incurred{' '}
            <input required type="date" value={expForm.incurred_on} onChange={(e) => setExpForm({ ...expForm, incurred_on: e.target.value })} />
          </label>{' '}
          <label>Paid (optional){' '}
            <input type="date" value={expForm.paid_on} onChange={(e) => setExpForm({ ...expForm, paid_on: e.target.value })} />
          </label>{' '}
          <button type="submit" disabled={Boolean(busy)}>Add expense</button>
        </form>
        {!loading && data.expenses.length === 0 && <p>No expenses recorded yet.</p>}
        {data.expenses.map((e) => (
          <p key={e.id}>{e.incurred_on} — {e.category}: KES {e.amount}{e.paid_on ? ` (paid ${e.paid_on})` : ' (payment date not recorded)'} {e.description || ''}</p>
        ))}
      </section>

      <section aria-labelledby="maintenance-heading">
        <h3 id="maintenance-heading">Maintenance</h3>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            create('/api/operations/maintenance', {
              property_id: Number(maintForm.property_id), title: maintForm.title, priority: maintForm.priority,
            }, () => setMaintForm({ property_id: '', title: '', priority: 'normal' }))
          }}
        >
          <label>Property{' '}
            <select required value={maintForm.property_id} onChange={(e) => setMaintForm({ ...maintForm, property_id: e.target.value })}>
              <option value="">Select…</option>{propertyOptions}
            </select>
          </label>{' '}
          <label>Title{' '}
            <input required value={maintForm.title} maxLength={150} onChange={(e) => setMaintForm({ ...maintForm, title: e.target.value })} />
          </label>{' '}
          <label>Priority{' '}
            <select value={maintForm.priority} onChange={(e) => setMaintForm({ ...maintForm, priority: e.target.value })}>
              <option value="low">low</option><option value="normal">normal</option>
              <option value="high">high</option><option value="urgent">urgent</option>
            </select>
          </label>{' '}
          <button type="submit" disabled={Boolean(busy)}>Add request</button>
        </form>
        {!loading && data.requests.length === 0 && <p>No maintenance requests yet.</p>}
        {data.requests.map((r) => (
          <p key={r.id}>
            {r.title} ({r.priority}, {r.status}){' '}
            {r.status !== 'done' && (
              <button type="button" disabled={Boolean(busy)} onClick={() => act(`/api/operations/maintenance/${r.id}`, { status: 'done' })}>Mark done</button>
            )}
          </p>
        ))}
      </section>

      <section aria-labelledby="deposits-heading">
        <h3 id="deposits-heading">Deposits</h3>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            create('/api/operations/deposits', {
              lease_id: Number(depForm.lease_id), amount: depForm.amount,
            }, () => setDepForm({ lease_id: '', amount: '' }))
          }}
        >
          <label>Lease ID{' '}
            <select required value={depForm.lease_id} onChange={(e) => setDepForm({ ...depForm, lease_id: e.target.value })}>
              <option value="">Select…</option>
              {data.leases.map((l) => <option key={l.id} value={l.id}>#{l.id} (unit {l.unit_id})</option>)}
            </select>
          </label>{' '}
          <label>Amount KES{' '}
            <input required inputMode="decimal" value={depForm.amount} onChange={(e) => setDepForm({ ...depForm, amount: e.target.value })} />
          </label>{' '}
          <button type="submit" disabled={Boolean(busy)}>Record deposit</button>
        </form>
        {!loading && data.deposits.length === 0 && <p>No deposits recorded yet.</p>}
        {data.deposits.map((d) => (
          <p key={d.id}>
            Lease {d.lease_id}: KES {d.amount} ({d.status}){' '}
            {d.status === 'held' && (
              <>
                <button type="button" disabled={Boolean(busy)} onClick={() => act(`/api/operations/deposits/${d.id}`, { status: 'applied' })}>Apply</button>{' '}
                <button type="button" disabled={Boolean(busy)} onClick={() => act(`/api/operations/deposits/${d.id}`, { status: 'refunded' })}>Refund</button>
              </>
            )}
          </p>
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
