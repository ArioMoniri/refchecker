import { useState } from 'react'
import { createPortal } from 'react-dom'
import { getCheckRetractions } from '../../utils/api'
import { errorText } from '../../utils/errorText'
import { openExternal, isTauri } from '../../utils/tauriBridge'
import Button from '../common/Button'
import LabelSizer from '../common/LabelSizer'
import { useActionGrid } from './ActionPanelGrid'

const GRID_ID = 'retractions'

// Every label this control can show — the longest decides the reserved width so
// the rest↔checking↔result swap never resizes the button (BUTTON_DESIGN §3.1).
const RETRACTION_LABELS = [
  'Check for retractions',
  'Checking retractions…',
  'None retracted — re-check',
  'Not checked — try again',
  '99 retracted — re-check',
  '99 withdrawn — re-check',
  '99 with notices — re-check',
  'Not all checked — re-check',
]

// 14px action glyphs (BUTTON_DESIGN §1.4): refresh after a check, crossed-circle
// before. Rendered into the Button's fixed 16×16 icon slot.
const REFRESH_ICON = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round"><path d="M23 4v6h-6" /><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10" /></svg>
)
const CROSS_ICON = (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round"><circle cx="12" cy="12" r="10" /><line x1="4.9" y1="4.9" x2="19.1" y2="19.1" /></svg>
)

// Most serious first. The wording matches refchecker.notices.summary_lines.
const GROUPS = [
  { status: 'retracted', heading: 'Retracted, in full or in part', tone: 'error' },
  { status: 'withdrawn', heading: 'Withdrawn or removed', tone: 'error' },
  { status: 'concern', heading: 'Expression of concern', tone: 'warning' },
  { status: 'corrected', heading: 'Corrected', tone: 'info' },
  { status: 'title_differs', heading: 'Notice on a DOI whose record has a different title: check the DOI', tone: 'warning' },
]
const SERIOUS = ['retracted', 'withdrawn', 'concern']

function ExternalLink({ href, children }) {
  if (!href) return null
  return (
    <a href={href} onClick={(e) => { if (isTauri()) { e.preventDefault(); openExternal(href) } }}
      target="_blank" rel="noopener noreferrer" className="ml-1.5 underline" style={{ color: 'var(--color-accent)' }}>{children}</a>
  )
}

function Notice({ notice }) {
  return (
    <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
      {notice.label}{notice.date ? `, ${notice.date}` : ''}
      <ExternalLink href={notice.url}>Read the notice</ExternalLink>
      <span className="ml-1.5" style={{ color: 'var(--color-text-muted)' }}>{(notice.sources || []).join(', ')}</span>
    </div>
  )
}

const recordUrl = (item) => (item.doi ? `https://doi.org/${item.doi}` : item.arxiv_id ? `https://arxiv.org/abs/${item.arxiv_id}` : '')

function Item({ item }) {
  return (
    <li>
      <div style={{ color: 'var(--color-text-primary)' }}>
        <span style={{ color: 'var(--color-text-muted)' }}>[{item.index}]</span> {item.title || item.record_title || item.doi}
        <ExternalLink href={recordUrl(item)}>{item.doi ? 'DOI' : 'arXiv'}</ExternalLink>
      </div>
      {item.status === 'title_differs' && (
        <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>The record is titled: {item.record_title}</div>
      )}
      {item.acknowledged && (item.status === 'retracted' || item.status === 'withdrawn') && (
        <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>The reference already says so.</div>
      )}
      {(item.notices || []).map((n, i) => <Notice key={`${n.kind}-${n.doi}-${i}`} notice={n} />)}
    </li>
  )
}

function Published({ item }) {
  const p = item.published
  const place = [p.venue, p.year].filter(Boolean).join(', ') || p.journal_ref || p.doi
  return (
    <li>
      <span style={{ color: 'var(--color-text-muted)' }}>[{item.index}]</span> {item.title}
      <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        {place}<ExternalLink href={p.url}>DOI</ExternalLink>
      </div>
      {SERIOUS.includes(p.status) && (p.notices || []).map((n, i) => <Notice key={i} notice={{ ...n, label: `The published version: ${n.label}` }} />)}
    </li>
  )
}

/**
 * On-demand "what was published about the cited works since?" lookup:
 * retractions, withdrawals, expressions of concern, corrections, and the
 * journal version of cited preprints (backend /check/:id/retractions, shared
 * core refchecker.notices). A source that did not answer is said so and never
 * shown as clean. It does not change any reference's status.
 */
export default function RetractionCheck({ checkId, references }) {
  const [state, setState] = useState({ loading: false, data: null, error: null })
  // Grid coordinator (null when rendered standalone / in tests → legacy layout).
  // Called before the early return so the hook order is stable (rules-of-hooks).
  const grid = useActionGrid()
  const hasId = Array.isArray(references) && references.some((r) => r?.doi || r?.verified_doi || r?.arxiv_id)
  if (!checkId || checkId <= 0 || !hasId) return null

  const run = async () => {
    setState({ loading: true, data: null, error: null })
    try {
      const res = await getCheckRetractions(checkId)
      setState({ loading: false, data: res.data, error: null })
    } catch (e) {
      setState({ loading: false, data: null, error: errorText(e) })
    }
  }

  const d = state.data
  const results = Array.isArray(d?.results) ? d.results : []
  const having = (status) => results.filter((r) => r.status === status)
  const retracted = having('retracted').length
  const withdrawn = having('withdrawn').length
  const notices = GROUPS.reduce((n, g) => n + having(g.status).length, 0)
  const published = results.filter((r) => r.published)
  const publishedNotices = published.filter((r) => SERIOUS.includes(r.published.status)).length
  const noId = having('no_doi').length
  const failed = results.filter((r) => r.status === 'unknown' && r.lookup_failed).length
  const unknown = having('unknown').length - failed
  const answered = results.length - noId - failed - unknown

  const checked = !!d
  // The button stays clickable after a check so you can re-run it. Green only
  // when something was answered, nothing failed and nothing was found; geometry
  // never changes across the states (BUTTON_DESIGN §3.1, R52).
  const variant = !checked ? 'outline'
    : retracted + withdrawn > 0 ? 'status-error'
      : notices + publishedNotices > 0 || failed > 0 ? 'status-warning'
        : answered > 0 ? 'status-success' : 'outline'
  const btnLabel = state.loading ? 'Checking retractions…'
    : !checked ? 'Check for retractions'
      : retracted ? `${retracted} retracted — re-check`
        : withdrawn ? `${withdrawn} withdrawn — re-check`
          : notices + publishedNotices ? `${notices + publishedNotices} with notices — re-check`
            : !answered ? 'Not checked — try again'
              : failed ? 'Not all checked — re-check' : 'None retracted — re-check'

  // In the 2×2 action grid, clicking the pill runs the check AND opens this
  // panel's details in the shared full-width region below the grid.
  const onTrigger = () => { run(); if (grid) grid.open(GRID_ID) }

  const trigger = (
    <Button size="pill" variant={variant} onClick={onTrigger} loading={state.loading}
      icon={checked ? REFRESH_ICON : CROSS_ICON}
      className={grid ? 'rc-grid-trigger' : ''}
      title="Look up retractions, withdrawals, expressions of concern, corrections and journal versions of preprints — runs again each click">
      <LabelSizer candidates={RETRACTION_LABELS}>{btnLabel}</LabelSizer>
    </Button>
  )

  const details = (
    <>
      {state.error && <div className="text-xs" style={{ color: 'var(--color-error)' }}>{state.error}</div>}
      {d && GROUPS.map(({ status, heading, tone }) => {
        const found = having(status)
        if (!found.length) return null
        return (
          <section key={status} aria-label={heading} className="rounded-lg p-3 text-sm"
            style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)' }}>
            <div style={{ fontWeight: 500, color: `var(--color-${tone})` }}>{heading} ({found.length})</div>
            <ul className="mt-1.5 space-y-1.5">{found.map((r, i) => <Item key={`${r.index}-${i}`} item={r} />)}</ul>
          </section>
        )
      })}
      {published.length > 0 && (
        <section aria-label="Cited as a preprint, published since" className="rounded-lg p-3 text-sm"
          style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)', color: 'var(--color-text-primary)' }}>
          <div style={{ fontWeight: 500 }}>Cited as a preprint, published since ({published.length})</div>
          <ul className="mt-1.5 space-y-1.5">{published.map((r, i) => <Published key={`${r.index}-${i}`} item={r} />)}</ul>
        </section>
      )}
      {d && (
        /* A caption (BUTTON_DESIGN §2.2): plain muted text, no card. */
        <div className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
          {notices + publishedNotices > 0 ? '' : answered > 0 ? 'No notices found. ' : 'No reference could be checked. '}{answered} of {results.length} references looked up in Crossref (with Retraction Watch), OpenAlex and arXiv
          {noId > 0 ? ` · ${noId} had no DOI or arXiv id` : ''}
          {unknown > 0 ? ` · ${unknown} not in these sources under this title` : ''}
          {failed > 0 ? ` · ${failed} got no answer, run it again` : ''}
          . {notices + publishedNotices > 0 ? 'Read the notice before you act.' : 'This does not prove that a work was never corrected or retracted.'}
        </div>
      )}
    </>
  )

  const hasDetails = !!(state.error || d)

  // Grid mode: trigger lives in its 2×2 cell; details portal full-width below.
  if (grid) {
    return (
      <div className="rc-grid-cell">
        {trigger}
        {grid.isOpen(GRID_ID) && hasDetails && grid.host
          ? createPortal(<div className="rc-action-details flex flex-col" style={{ gap: 'var(--control-caption-gap)' }}>{details}</div>, grid.host)
          : null}
      </div>
    )
  }

  // Legacy stacked layout (unchanged): pill then caption/card directly under it.
  return (
    <div className="flex flex-col" style={{ gap: 'var(--control-caption-gap)' }}>
      <div>{trigger}</div>
      {details}
    </div>
  )
}
