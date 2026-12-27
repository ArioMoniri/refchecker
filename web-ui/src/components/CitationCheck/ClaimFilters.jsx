import Menu from './Menu'
import VerdictIcon from './VerdictIcon'
import { EMPTY_FILTERS, SHORT_LABELS, VERDICTS, hasFilters } from './citationCheck'

const toggle = (list, value) => (list.includes(value) ? list.filter((item) => item !== value) : [...list, value])

function Option({ type = 'checkbox', name, checked, onChange, children }) {
  return (
    <label className="cc-option">
      <input type={type} name={name} checked={checked} onChange={onChange} />
      {children}
    </label>
  )
}

export default function ClaimFilters({ filters, onChange, bases, references, shown, total, buttonRef }) {
  const set = (changes) => onChange({ ...filters, ...changes })
  const withCount = (label, count) => (count ? `${label} (${count})` : label)
  const reference = references.find((row) => row.ref_id === filters.refId)
  return (
    <div className="cc-bar" style={{ minHeight: 40, flexWrap: 'wrap', padding: '4px 12px' }} role="group" aria-label="Filter claims">
      <Menu label={withCount('Verdict', filters.verdicts.length)} align="left" buttonRef={buttonRef}>
        {VERDICTS.map((verdict) => (
          <Option key={verdict} checked={filters.verdicts.includes(verdict)} onChange={() => set({ verdicts: toggle(filters.verdicts, verdict) })}>
            <VerdictIcon verdict={verdict} size={16} /> {SHORT_LABELS[verdict]}
          </Option>
        ))}
      </Menu>
      <Menu label={filters.review === 'all' ? 'Review' : { open: 'Not reviewed', done: 'Reviewed' }[filters.review]} align="left">
        {[['all', 'All claims'], ['open', 'Not reviewed'], ['done', 'Reviewed']].map(([value, label]) => (
          <Option key={value} type="radio" name="cc-review" checked={filters.review === value} onChange={() => set({ review: value })}>{label}</Option>
        ))}
      </Menu>
      <Menu label={withCount('More filters', filters.bases.length + (filters.refId ? 1 : 0))} align="left">
        <strong className="cc-small cc-secondary">Text that was read</strong>
        {[...Object.entries(bases || {}), ['none', 'No text']].map(([value, label]) => (
          <Option key={value} checked={filters.bases.includes(value)} onChange={() => set({ bases: toggle(filters.bases, value) })}>{label}</Option>
        ))}
        <label className="cc-small cc-secondary" style={{ display: 'block', marginTop: 8 }}>
          Reference
          <select className="cc-input" style={{ width: '100%' }} value={filters.refId || ''} onChange={(event) => set({ refId: event.target.value || null })}>
            <option value="">All references</option>
            {references.map((row) => <option key={row.ref_id} value={row.ref_id}>{`${row.number}. ${row.title || 'No title'}`.slice(0, 80)}</option>)}
          </select>
        </label>
      </Menu>
      {hasFilters(filters) && (
        <>
          <span className="cc-small cc-secondary">{`${shown} of ${total} shown${reference ? `, reference ${reference.number}` : ''}`}</span>
          <button type="button" className="cc-link" onClick={() => onChange(EMPTY_FILTERS)}>Clear filters</button>
        </>
      )}
    </div>
  )
}
