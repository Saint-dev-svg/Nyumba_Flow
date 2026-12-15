import { cloneElement, isValidElement, useId } from 'react'

/**
 * Shared UI primitives (UI Refinement Stage B).
 * One button model (primary/secondary/danger/ghost × compact),
 * token-based alerts, labelled fields with error association,
 * status pills, loading/empty states. Existing class-based
 * `.primary-button` etc. remain supported during migration.
 */
export function Button({ variant = 'primary', compact = false, className = '', type = 'button', children, ...props }) {
  const variantClass = {
    primary: 'ui-btn-primary',
    secondary: 'ui-btn-secondary',
    danger: 'ui-btn-danger',
    ghost: 'ui-btn-ghost',
  }[variant] || 'ui-btn-primary'
  const classes = ['ui-btn', variantClass, compact ? 'ui-btn-compact' : '', className].filter(Boolean).join(' ')
  return (
    <button type={type} className={classes} {...props}>
      {children}
    </button>
  )
}

export function Alert({ tone = 'error', children, ...props }) {
  const role = tone === 'error' ? 'alert' : 'status'
  return (
    <div className={`ui-alert ui-alert-${tone}`} role={role} {...props}>
      {children}
    </div>
  )
}

export function Field({ label, error, hint, children, htmlFor }) {
  const autoId = useId()
  const inputId = htmlFor || autoId
  const errorId = error ? `${inputId}-error` : undefined
  const hintId = hint ? `${inputId}-hint` : undefined
  // Clone the control to wire aria attributes when a single element is passed.
  let control = children
  if (isValidElement(children)) {
    control = cloneElement(children, {
      id: children.props.id || inputId,
      'aria-invalid': error ? true : children.props['aria-invalid'],
      'aria-describedby': [hintId, errorId, children.props['aria-describedby']].filter(Boolean).join(' ') || undefined,
    })
  }
  return (
    <div className="field-group ui-field">
      <label htmlFor={inputId}>{label}</label>
      {control}
      {hint && !error && <p id={hintId} className="ui-field-hint">{hint}</p>}
      {error && (
        <p id={errorId} className="ui-field-error" role="alert">{error}</p>
      )}
    </div>
  )
}

export function StatusPill({ tone = 'neutral', children }) {
  return <span className={`ui-pill ui-pill-${tone}`}>{children}</span>
}

// eslint-disable-next-line react-refresh/only-export-components -- plain helper exported alongside components
export function invoicePillTone(status) {
  return {
    draft: 'warning',
    issued: 'info',
    partially_paid: 'info',
    paid: 'success',
    overdue: 'error',
    void: 'neutral',
  }[status] || 'neutral'
}

export function LoadingState({ message = 'Loading…' }) {
  return (
    <div className="overview-message" role="status" aria-live="polite">
      <span className="loading-dot" aria-hidden="true" /> {message}
    </div>
  )
}

export function EmptyState({ title, children, action }) {
  return (
    <div className="overview-empty compact-empty">
      {title && <h4>{title}</h4>}
      {children}
      {action}
    </div>
  )
}
