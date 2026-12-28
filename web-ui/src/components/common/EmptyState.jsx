import Icon from './Icon'

/** Nothing to show, and why. `action` is the one useful next step. */
export default function EmptyState({ icon, title, children, action, className = '' }) {
  return (
    <div className={`rc-empty ${className}`.trim()}>
      {icon && <Icon name={icon} size={18} className="rc-empty-icon" />}
      <p className="rc-empty-title">{title}</p>
      {children && <p className="rc-empty-text">{children}</p>}
      {action && <div className="mt-3">{action}</div>}
    </div>
  )
}
