import Icon from './Icon'

/**
 * Inline message: what happened, why, and what to do next. Solid surface.
 * Errors are announced at once, everything else politely.
 */
export default function Notice({ tone = 'info', title, children, action, onDismiss, className = '' }) {
  return (
    <div
      role={tone === 'error' ? 'alert' : 'status'}
      className={`rc-notice rc-notice-${tone} ${className}`.trim()}
    >
      <Icon name={tone === 'success' ? 'check' : tone === 'info' ? 'info' : 'alert'} className="rc-notice-icon" />
      <div className="rc-notice-text">
        {title && <div className="rc-notice-title">{title}</div>}
        {children && <div>{children}</div>}
      </div>
      {action}
      {onDismiss && (
        <button type="button" className="rc-iconbtn rc-iconbtn-sm rc-control" onClick={onDismiss} aria-label="Dismiss message" title="Dismiss message">
          <Icon name="close" size={14} />
        </button>
      )}
    </div>
  )
}
