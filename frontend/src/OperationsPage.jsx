import { useCallback, useEffect, useState } from 'react'
import { apiRequest, getAccessToken } from './api/client.js'
import { Alert, Button, LoadingState } from './components/ui.jsx'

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
    <section className="management-page operations-page" aria-labelledby="operations-heading">
      <div className="management-page-heading">
        <div>
          <p className="eyebrow">Day to day</p>
          <h2 id="operations-heading">Operations</h2>
        </div>
        <Button variant="secondary" compact onClick={load} disabled={loading}>Refresh</Button>
      </div>
      {error && <Alert tone="error">{error}</Alert>}
      {loading && <LoadingState message="Loading operations…" />}

      <section className="operations-card" aria-labelledby="vacancies-heading">
        <h3 id="vacancies-heading">Vacancies ({data.vacancies.length})</h3>
        {!loading && data.vacancies.length === 0 && <p className="operations-empty">No vacant units.</p>}
        <ul className="operations-list">
          {data.vacancies.map((v) => (
            <li key={v.unit_id}>
              <span><strong>{v.property_name}</strong> — Unit {v.unit_number}</span>
              <span>KES {v.monthly_rent}/month</span>
            </li>
          ))}
        </ul>
      </section>

      <section className="operations-card" aria-labelledby="expenses-heading">
        <h3 id="expenses-heading">Expenses</h3>
        <form
          className="management-form operations-form"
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
          <div className="management-fields">
            <div className="field-group">
              <label htmlFor="ops-exp-property">Property</label>
              <select id="ops-exp-property" required value={expForm.property_id} onChange={(e) => setExpForm({ ...expForm, property_id: e.target.value })}>
                <option value="">Select…</option>{propertyOptions}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="ops-exp-category">Category</label>
              <select id="ops-exp-category" value={expForm.category} onChange={(e) => setExpForm({ ...expForm, category: e.target.value })}>
                {EXPENSE_CATEGORIES.map((c) => <option key={c} value={c}>{c.replaceAll('_', ' ')}</option>)}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="ops-exp-amount">Amount (KES)</label>
              <input id="ops-exp-amount" required inputMode="decimal" value={expForm.amount} onChange={(e) => setExpForm({ ...expForm, amount: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="ops-exp-incurred">Incurred</label>
              <input id="ops-exp-incurred" required type="date" value={expForm.incurred_on} onChange={(e) => setExpForm({ ...expForm, incurred_on: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="ops-exp-paid">Paid <span className="optional-label">(optional)</span></label>
              <input id="ops-exp-paid" type="date" value={expForm.paid_on} onChange={(e) => setExpForm({ ...expForm, paid_on: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="ops-exp-desc">Description <span className="optional-label">(optional)</span></label>
              <input id="ops-exp-desc" value={expForm.description} onChange={(e) => setExpForm({ ...expForm, description: e.target.value })} />
            </div>
          </div>
          <div className="management-form-actions">
            <Button type="submit" compact disabled={Boolean(busy)}>Add expense</Button>
          </div>
        </form>
        {!loading && data.expenses.length === 0 && <p className="operations-empty">No expenses recorded yet.</p>}
        <ul className="operations-list">
          {data.expenses.map((e) => (
            <li key={e.id}>
              <span>{e.incurred_on} — {e.category.replaceAll('_', ' ')}{e.description ? ` · ${e.description}` : ''}</span>
              <span>KES {e.amount}{e.paid_on ? ` · paid ${e.paid_on}` : ' · payment date not recorded'}</span>
            </li>
          ))}
        </ul>
      </section>

      <section className="operations-card" aria-labelledby="maintenance-heading">
        <h3 id="maintenance-heading">Maintenance</h3>
        <form
          className="management-form operations-form"
          onSubmit={(e) => {
            e.preventDefault()
            create('/api/operations/maintenance', {
              property_id: Number(maintForm.property_id), title: maintForm.title, priority: maintForm.priority,
            }, () => setMaintForm({ property_id: '', title: '', priority: 'normal' }))
          }}
        >
          <div className="management-fields">
            <div className="field-group">
              <label htmlFor="ops-maint-property">Property</label>
              <select id="ops-maint-property" required value={maintForm.property_id} onChange={(e) => setMaintForm({ ...maintForm, property_id: e.target.value })}>
                <option value="">Select…</option>{propertyOptions}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="ops-maint-title">Title</label>
              <input id="ops-maint-title" required value={maintForm.title} maxLength={150} onChange={(e) => setMaintForm({ ...maintForm, title: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="ops-maint-priority">Priority</label>
              <select id="ops-maint-priority" value={maintForm.priority} onChange={(e) => setMaintForm({ ...maintForm, priority: e.target.value })}>
                <option value="low">low</option><option value="normal">normal</option>
                <option value="high">high</option><option value="urgent">urgent</option>
              </select>
            </div>
          </div>
          <div className="management-form-actions">
            <Button type="submit" compact disabled={Boolean(busy)}>Add request</Button>
          </div>
        </form>
        {!loading && data.requests.length === 0 && <p className="operations-empty">No maintenance requests yet.</p>}
        <ul className="operations-list">
          {data.requests.map((r) => (
            <li key={r.id}>
              <span><strong>{r.title}</strong> ({r.priority}, {r.status})</span>
              {r.status !== 'done' && (
                <Button variant="secondary" compact disabled={Boolean(busy)} onClick={() => act(`/api/operations/maintenance/${r.id}`, { status: 'done' })}>Mark done</Button>
              )}
            </li>
          ))}
        </ul>
      </section>

      <section className="operations-card" aria-labelledby="deposits-heading">
        <h3 id="deposits-heading">Deposits</h3>
        <form
          className="management-form operations-form"
          onSubmit={(e) => {
            e.preventDefault()
            create('/api/operations/deposits', {
              lease_id: Number(depForm.lease_id), amount: depForm.amount,
            }, () => setDepForm({ lease_id: '', amount: '' }))
          }}
        >
          <div className="management-fields">
            <div className="field-group">
              <label htmlFor="ops-dep-lease">Lease</label>
              <select id="ops-dep-lease" required value={depForm.lease_id} onChange={(e) => setDepForm({ ...depForm, lease_id: e.target.value })}>
                <option value="">Select…</option>
                {data.leases.map((l) => <option key={l.id} value={l.id}>Lease #{l.id} (unit {l.unit_id})</option>)}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="ops-dep-amount">Amount (KES)</label>
              <input id="ops-dep-amount" required inputMode="decimal" value={depForm.amount} onChange={(e) => setDepForm({ ...depForm, amount: e.target.value })} />
            </div>
          </div>
          <div className="management-form-actions">
            <Button type="submit" compact disabled={Boolean(busy)}>Record deposit</Button>
          </div>
        </form>
        {!loading && data.deposits.length === 0 && <p className="operations-empty">No deposits recorded yet.</p>}
        <ul className="operations-list">
          {data.deposits.map((d) => (
            <li key={d.id}>
              <span>Lease {d.lease_id}: <strong>KES {d.amount}</strong> ({d.status})</span>
              {d.status === 'held' && (
                <span>
                  <Button variant="secondary" compact disabled={Boolean(busy)} onClick={() => act(`/api/operations/deposits/${d.id}`, { status: 'applied' })}>Apply</Button>{' '}
                  <Button variant="danger" compact disabled={Boolean(busy)} onClick={() => act(`/api/operations/deposits/${d.id}`, { status: 'refunded' })}>Refund</Button>
                </span>
              )}
            </li>
          ))}
        </ul>
      </section>

      <section className="operations-card" aria-labelledby="exports-heading">
        <h3 id="exports-heading">Exports</h3>
        <p>
          <Button variant="secondary" compact onClick={() => downloadCsv('/api/operations/exports/invoices.csv', 'invoices.csv').catch((e) => setError(e.message))}>Invoices CSV</Button>
          {' '}
          <Button variant="secondary" compact onClick={() => downloadCsv('/api/operations/exports/payments.csv', 'payments.csv').catch((e) => setError(e.message))}>Payments CSV</Button>
        </p>
      </section>
    </section>
  )
}
