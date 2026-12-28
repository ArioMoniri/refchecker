import { useCallback, useEffect, useRef, useState } from 'react'
import { listSeenReferences, clearSeenReferences, backfillSeenReferences } from '../../utils/api'
import { countLabel } from '../../utils/formatters'
import { errorText } from '../../utils/errorText'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useViewStore } from '../../stores/useViewStore'
import EmptyState from '../common/EmptyState'
import Icon, { Spinner } from '../common/Icon'
import Notice from '../common/Notice'
import StatusMark from '../common/StatusMark'
import lazyPanel from '../common/lazyPanel'
import { useConfirm } from '../common/useConfirm'

const GraphLibraryView = lazyPanel(() => import('./GraphLibraryView'), { overlay: true })

/**
 * "Seen References" — a single global view of every reference RefChecker
 * has ever verified, deduped by DOI / arXiv ID / normalized title. Each
 * row counts the checks it was seen in, so frequently cited sources stand out.
 *
 * Backed by GET /api/references/seen. Search box hits the server-side
 * substring filter so the local memory stays bounded on large libraries.
 */
const PAGE = 100

export default function SeenReferencesView() {
  const [page, setPage] = useState(null) // the last answer of the server
  const [loading, setLoading] = useState(true)
  const [loadError, setLoadError] = useState(null)
  const [error, setError] = useState(null)
  const [q, setQ] = useState('')
  // What is asked for: the search as last typed (after a pause) and the first row.
  const [asked, setAsked] = useState({ q: '', offset: 0 })
  const [backfillBusy, setBackfillBusy] = useState(false)
  const [backfillStatus, setBackfillStatus] = useState(null)
  const [showGraph, setShowGraph] = useState(false)
  const latest = useRef(0)
  const top = useRef(null)
  const [confirm, confirmDialog] = useConfirm()

  const items = page?.items || []
  const total = page?.total || 0
  const matching = page?.matching ?? total
  const growth = page?.recent_growth || {}
  const canManage = page?.can_manage !== false

  const load = useCallback(async () => {
    const request = ++latest.current
    setLoading(true)
    try {
      const { data } = await listSeenReferences(PAGE, asked.offset, asked.q)
      if (request !== latest.current) return
      setPage(data)
      setLoadError(null)
    } catch (e) {
      if (request === latest.current) setLoadError(errorText(e))
    } finally {
      if (request === latest.current) setLoading(false)
    }
  }, [asked])
  useEffect(() => { load() }, [load])

  const goTo = (offset) => {
    setAsked((prev) => ({ ...prev, offset: Math.max(0, offset) }))
    top.current?.scrollIntoView?.({ block: 'start' })
  }
  /** Back to the first row, whatever page is open. Always asks the server again. */
  const reload = () => setAsked((prev) => ({ ...prev, offset: 0 }))

  useEffect(() => {
    const timer = setTimeout(() => setAsked((prev) => (prev.q === q.trim() ? prev : { q: q.trim(), offset: 0 })), 250)
    return () => clearTimeout(timer)
  }, [q])

  // References of a check that just finished appear without a manual refresh.
  useEffect(() => {
    window.addEventListener('refchecker:check-completed', reload)
    return () => window.removeEventListener('refchecker:check-completed', reload)
  }, [])

  const handleClearCache = async () => {
    const ok = await confirm({
      title: 'Clear all seen references?',
      description: "Every saved verification is removed. This can't be undone.",
      actionLabel: 'Clear references',
      destructive: true,
    })
    if (!ok) return
    setError(null)
    try {
      await clearSeenReferences()
      reload()
    } catch (e) {
      setError(`The references could not be cleared. ${errorText(e)}`)
    }
  }

  const handleBackfill = async () => {
    const ok = await confirm({
      title: 'Add references from past checks?',
      description: 'Every finished check in the history is read again. References that are missing here are added, and each one is counted once per check.',
      actionLabel: 'Add references',
    })
    if (!ok) return
    setBackfillBusy(true)
    setBackfillStatus('Reading past checks')
    setError(null)
    try {
      const { data: d = {} } = await backfillSeenReferences()
      setBackfillStatus([
        `Read ${countLabel(d.walked_refs ?? 0, 'reference')} from ${countLabel(d.walked_checks ?? 0, 'check')}: ${d.inserted ?? 0} added, the others were already here.`,
        d.skipped_no_identity ? `${d.skipped_no_identity} could not be added: no DOI, arXiv ID or usable title.` : '',
        d.errors ? `${d.errors} could not be saved. Try again.` : '',
      ].filter(Boolean).join(' '))
      reload()
    } catch (e) {
      setBackfillStatus(null)
      setError(`Past checks could not be read. ${errorText(e)}`)
    } finally {
      setBackfillBusy(false)
    }
  }

  const parseAuthors = (raw) => {
    if (!raw) return ''
    if (typeof raw !== 'string') return String(raw)
    if (raw.startsWith('[')) {
      try {
        const arr = JSON.parse(raw)
        return Array.isArray(arr) ? arr.slice(0, 3).join(', ') + (arr.length > 3 ? ', et al.' : '') : raw
      } catch { /* fallthrough */ }
    }
    return raw
  }

  // Resolve an outbound URL for every row. Priority:
  //   DOI → arXiv → verified_url → S2 search by title (always-on
  //   fallback so every row has an Open button, even refs that landed
  //   in the library via the hash-only identity key).
  const renderUrl = (item) => {
    if (item.doi) return `https://doi.org/${item.doi.replace(/^https?:\/\/(dx\.)?doi\.org\//i, '')}`
    if (item.arxiv_id) return `https://arxiv.org/abs/${item.arxiv_id}`
    if (item.verified_url) return item.verified_url
    if (item.title) return `https://www.semanticscholar.org/search?q=${encodeURIComponent(item.title)}`
    return null
  }

  // Jump the user to the originating check in the History sidebar.
  // Falls back to opening the check via selectCheck when we have an id;
  // if the row has no last_seen_check_id (older rows or pre-v0.7.27
  // upserts) the chip is hidden.
  const selectCheck = useHistoryStore(s => s.selectCheck)
  const setView = useViewStore(s => s.setView)
  const openSourceCheck = (checkId) => {
    if (!checkId) return
    try { selectCheck?.(checkId, { force: true }) } catch { /* */ }
    // Bounce the user out of Seen Refs back to Current check view.
    setView('check')
  }

  return (
    <div className="space-y-3" ref={top}>
      {confirmDialog}
      <div className="rc-card p-4 flex items-center justify-between gap-3 flex-wrap">
        <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          <strong style={{ color: 'var(--color-text-primary)', fontWeight: 500 }}>{page ? total : '…'}</strong> unique {total === 1 ? 'reference' : 'references'} seen
          {asked.q && page ? ` · ${matching} ${matching === 1 ? 'matches' : 'match'} the search` : ''}
          {(growth.last_24_hours > 0 || growth.last_7_days > 0) && ` · ${growth.last_24_hours} new in the last 24 hours, ${growth.last_7_days} in the last 7 days`}
          {page?.shared && <div style={{ marginTop: 4 }}>Everyone on this server shares this list.{canManage ? '' : ' Only an administrator can clear it.'}</div>}
          {page?.db_path && (
            <div style={{ color: 'var(--color-text-muted)', marginTop: 4 }}>
              <span title={page.db_path}>Saved in <code>{page.db_path.split(/[\\/]/).slice(-2).join('/')}</code></span>
            </div>
          )}
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <input
            type="text"
            aria-label="Search seen references"
            placeholder="Search by title, author, or DOI"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            className="rc-input" style={{ width: 260, height: 28 }}
          />
          <button
            onClick={reload}
            disabled={loading}
            className="rc-iconbtn rc-control"
            aria-label="Refresh"
            title="Refresh"
          >
            <Icon name="refresh" />
          </button>
          <button
            onClick={() => setShowGraph(true)}
            disabled={total === 0}
            className="rc-btn rc-btn-outline rc-control"
            title="Show the library as a 3D graph: larger means seen in more checks, lines join works that share authors or a venue"
          >
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75">
              <circle cx="5" cy="6" r="2" /><circle cx="19" cy="7" r="2" /><circle cx="12" cy="18" r="2" />
              <line x1="6.7" y1="7" x2="10.5" y2="16.5" /><line x1="17.5" y1="8.5" x2="13.3" y2="16.7" /><line x1="7" y1="6.3" x2="17" y2="6.8" />
            </svg>
            3D graph
          </button>
          {canManage && <><button
            onClick={handleBackfill}
            disabled={backfillBusy}
            className="rc-btn rc-btn-outline rc-control"
            title="Read every finished check in the history again and add what is missing here"
          >
            {backfillBusy ? 'Adding' : 'Add from past checks'}
          </button>
          <button
            onClick={handleClearCache}
            className="rc-btn rc-btn-danger rc-control"
            disabled={total === 0}
            title="Remove every reference from this list"
          >
            Clear list
          </button></>}
        </div>
      </div>

      {backfillStatus && <Notice onDismiss={backfillBusy ? undefined : () => setBackfillStatus(null)}>{backfillStatus}</Notice>}
      {loadError && (
        <Notice tone="error" action={<button type="button" className="rc-btn rc-btn-outline rc-control" onClick={reload}>Retry</button>}>
          {`The list could not be loaded. ${loadError}`}
        </Notice>
      )}
      {error && <Notice tone="error" onDismiss={() => setError(null)}>{error}</Notice>}

      {loading && items.length === 0 ? (
        <div className="rc-card p-4 flex items-center gap-2" role="status" style={{ color: 'var(--color-text-secondary)' }}><Spinner /> Loading</div>
      ) : !page ? null : items.length === 0 ? (
        <div className="rc-card">
          {asked.q
            ? <EmptyState title="No seen reference matches this search" />
            : <EmptyState title="No references seen yet">References of every check are collected here, with their latest result.</EmptyState>}
        </div>
      ) : (
        <div className="rc-card divide-y">
          {items.map((it) => {
            const url = renderUrl(it)
            return (
              <div
                key={it.identity_key}
                className="px-4 py-2 flex items-center gap-3 text-[13px]"
              >
                <StatusMark status={it.status} size={16} />
                <div className="flex-1 min-w-0">
                  <div className="font-medium truncate" style={{ color: 'var(--color-text-primary)' }}>
                    {it.title || 'No title on record'}
                  </div>
                  <div className="text-xs truncate" style={{ color: 'var(--color-text-secondary)' }}>
                    {parseAuthors(it.authors)}
                    {it.year ? ` · ${it.year}` : ''}
                    {it.venue ? ` · ${it.venue}` : ''}
                    {it.matched_db ? ` · ${it.matched_db}` : ''}
                  </div>
                </div>
                <div className="text-xs flex-shrink-0 text-right" style={{ color: 'var(--color-text-muted)' }}>
                  seen in {countLabel(it.times_seen || 1, 'check')}
                  {it.last_seen_check_id && (
                    <div className="mt-0.5">
                      <button
                        type="button"
                        onClick={() => openSourceCheck(it.last_seen_check_id)}
                        title={it.last_seen_paper_title
                          ? `Open the check this ref was last seen in: "${it.last_seen_paper_title}"`
                          : 'Open the check this ref was last seen in'}
                        className="rc-text-btn"
                      >
                        in: {it.last_seen_paper_title
                          ? (it.last_seen_paper_title.length > 28 ? it.last_seen_paper_title.slice(0, 28) + '…' : it.last_seen_paper_title)
                          : `check #${it.last_seen_check_id}`}
                      </button>
                    </div>
                  )}
                </div>
                {url && <a href={url} target="_blank" rel="noreferrer" className="text-xs flex-shrink-0"
                  title={it.doi || it.arxiv_id || it.verified_url ? 'Open the record of this work' : 'Search Semantic Scholar for this title'}>
                  {it.doi || it.arxiv_id || it.verified_url ? 'Open' : 'Search'}
                </a>}
              </div>
            )
          })}
        </div>
      )}

      {/* Pagination */}
      {matching > PAGE && (
        <div className="flex items-center justify-center gap-2 pt-2">
          <button
            disabled={loading || asked.offset === 0}
            onClick={() => goTo(asked.offset - PAGE)}
            className="rc-btn rc-btn-outline rc-control"
            type="button"
          >Previous</button>
          <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            {asked.offset + 1}–{Math.min(asked.offset + PAGE, matching)} of {matching}
          </div>
          <button
            disabled={loading || asked.offset + PAGE >= matching}
            onClick={() => goTo(asked.offset + PAGE)}
            className="rc-btn rc-btn-outline rc-control"
            type="button"
          >Next</button>
        </div>
      )}
      {showGraph && (
        <GraphLibraryView onClose={() => setShowGraph(false)} />
      )}
    </div>
  )
}
