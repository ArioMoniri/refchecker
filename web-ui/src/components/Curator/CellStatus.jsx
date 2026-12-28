const SHAPES = {
  verified: <path d="M3 8.5l3.2 3.2L13 5" />,
  unverified: <path d="M8 3l5.5 10h-11z" />,
  conflict: <path d="M2.5 5.5h8M8 3l2.5 2.5L8 8M13.5 10.5h-8M8 8l-2.5 2.5L8 13" />,
  not_found: <path d="M4 8h8" />,
  not_processed: <><circle cx="8" cy="8" r="5" /><path d="M4.5 11.5l7-7" /></>,
}
const TINTS = {
  verified: 'var(--status-success-fill)',
  unverified: 'var(--status-warning-fill)',
  conflict: 'var(--status-error-fill)',
}

/** Status mark of a cell: a shape, never colour alone. The label is in the cell's name and the source pane. */
export default function CellStatus({ status }) {
  return (
    <span aria-hidden="true" className="inline-flex items-center justify-center rounded flex-shrink-0"
      style={{ width: 16, height: 16, backgroundColor: TINTS[status] || 'transparent', color: 'var(--color-text-secondary)' }}>
      <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
        {SHAPES[status]}
      </svg>
    </span>
  )
}

/** Text label with a neutral border, for papers and runs. */
export function StatusText({ children }) {
  return (
    <span className="inline-flex items-center px-2 py-0.5 text-xs font-medium rounded-full whitespace-nowrap"
      style={{ color: 'var(--color-text-secondary)', border: '1px solid var(--color-border)', backgroundColor: 'var(--color-bg-secondary)' }}>
      {children}
    </span>
  )
}
