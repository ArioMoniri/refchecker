import OutLink from './OutLink'

/** The marks only their makers can read, with the reason and where to ask. */
export default function CannotCheckList({ rows }) {
  if (!Array.isArray(rows) || rows.length === 0) return null
  return (
    <details className="text-sm" data-testid="cannot-check">
      <summary className="cursor-pointer font-medium" style={{ color: 'var(--color-text-primary)' }}>
        What cannot be checked, and why
      </summary>
      <ul className="mt-1.5 space-y-2">
        {rows.map((r) => (
          <li key={r.key || r.label} style={{ color: 'var(--color-text-secondary)' }}>
            <span style={{ color: 'var(--color-text-primary)' }}>{r.label}.</span> {r.reason}{' '}
            {r.link && <OutLink href={r.link}>{r.link_label || r.link}</OutLink>}
          </li>
        ))}
      </ul>
    </details>
  )
}
