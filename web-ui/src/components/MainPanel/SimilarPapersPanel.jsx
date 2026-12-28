import { useEffect, useReducer, useState } from 'react'
import { findSimilarPapers } from '../../utils/api'
import { openExternal } from '../../utils/tauriBridge'
import { errorText } from '../../utils/errorText'
import { countLabel } from '../../utils/formatters'
import Icon, { Spinner } from '../common/Icon'
import Notice from '../common/Notice'
import SegmentedControl from '../common/SegmentedControl'

/**
 * Module-level cache keyed by paperTitle. Survives tab unmount/remount
 * so switching from "Similar Papers" to another tab and back doesn't
 * blow away results the user already fetched.
 *
 * SIMILAR_CACHE holds completed responses; SIMILAR_INFLIGHT holds the
 * in-flight Promise + started timestamp so a tab swap mid-search
 * shows the same loading state when the user comes back instead of
 * letting the search appear cancelled.
 */
const SIMILAR_CACHE = new Map()
const SIMILAR_INFLIGHT = new Map()

/**
 * Post-check sibling of the References tab. On mount, asks the backend
 * which papers cite the most refs in common with the current paper
 * (recommendations + co-citation tally from Semantic Scholar). Each
 * candidate gets a one-click "Check this too" that re-uses the existing
 * /api/check pipeline. Disabled until a check has actually produced
 * references.
 */
// Discovery modes. Three CLEARLY-SCOPED, real-OpenAlex bibliography-overlap
// modes:
//   'references' — papers that SHARE REFERENCES with this paper (their
//                  bibliographies overlap this paper's references).
//   'citations'  — papers that SHARE CITATIONS with this paper (co-cited
//                  works: what the papers citing this one also cite).
//   'both'       — the union of the two.
const MODES = [
  { id: 'references', label: 'References' },
  { id: 'citations', label: 'Citations' },
  { id: 'both', label: 'Both' },
]

// Map any persisted/legacy mode value onto the current vocabulary so an
// older saved preference ('similar' / 'cites_refs') still resolves to a
// valid toggle instead of leaving none selected.
const LEGACY_MODE_MAP = {
  similar: 'both',
  cites_refs: 'both',
  reference: 'references',
  citation: 'citations',
}
function normalizeMode(mode) {
  if (MODES.some((m) => m.id === mode)) return mode
  return LEGACY_MODE_MAP[mode] || 'both'
}

// Extract a DOI or arXiv id from the source string (a URL or raw id) so
// 'cites_refs' mode can resolve the SOURCE paper on OpenAlex. Returns ''
// when nothing recognisable is present (then title-only resolution runs).
function deriveSourceId(paperSource) {
  const s = String(paperSource || '').trim()
  if (!s) return ''
  const doi = s.match(/10\.\d{4,9}\/[^\s"<>]+/i)
  if (doi) return doi[0]
  const arxivAbs = s.match(/arxiv\.org\/abs\/([^\s?#]+)/i)
  if (arxivAbs) return arxivAbs[1]
  const arxivRaw = s.match(/^arxiv:\s*(.+)$/i)
  if (arxivRaw) return arxivRaw[1].trim()
  if (/^\d{4}\.\d{4,5}(v\d+)?$/.test(s)) return s
  return ''
}

export default function SimilarPapersPanel({ references, paperTitle, paperSource, checkId, onCheckPaper }) {
  const paperId = deriveSourceId(paperSource)
  const [mode, setMode] = useState(() => normalizeMode('both'))
  // Cache key is BOTH article-specific AND mode-aware. In a batch, several
  // articles can share an (empty or identical) title, so keying on the title
  // alone made one article's Similar-papers result leak onto the others — the
  // result/inflight maps live at module scope and were shared across articles.
  // We key on the most specific stable id available for THIS article
  // (checkId → derived paperId → raw paperSource), falling back to the title
  // only when nothing else identifies it. That keeps each article's inflight
  // search and cached candidates fully independent.
  const articleKey =
    (checkId != null && checkId !== '' ? `check:${checkId}` : '') ||
    (paperId ? `id:${paperId}` : '') ||
    (paperSource ? `src:${paperSource}` : '') ||
    `title:${paperTitle || ''}`
  const cacheKey = `${mode}::${articleKey}`
  // Everything shown is read from the entry of this article and mode, so an
  // answer that arrives late lands under the mode it was asked for.
  const [, redraw] = useReducer(n => n + 1, 0)
  const cached = SIMILAR_CACHE.get(cacheKey)
  const inflight = SIMILAR_INFLIGHT.get(cacheKey)
  const loading = Boolean(inflight)
  const loaded = Boolean(cached)
  const candidates = cached?.candidates || []
  const [failure, setFailure] = useState(null) // { key, text }
  const error = failure?.key === cacheKey && !loading ? failure.text : null
  const searchStartedAt = inflight?.startedAt || null
  const [expandedShared, setExpandedShared] = useState(null) // paperId of expanded

  const refsForRequest = (references || [])
    .filter((r) => r && (r.doi || r.arxiv_id || r.title))
    .map((r) => ({ doi: r.doi, arxiv_id: r.arxiv_id, title: r.title, authors: r.authors }))

  const load = () => {
    if (SIMILAR_INFLIGHT.has(cacheKey)) return
    setFailure(null)
    const promise = findSimilarPapers({
      references: refsForRequest,
      paper_title: paperTitle,
      paper_id: paperId || undefined,
      limit: 5,
      mode,
    }).then(res => {
      SIMILAR_CACHE.set(cacheKey, {
        candidates: res.data?.candidates || [],
        knowsPaper: res.data?.source_work !== null,
        unanswered: res.data?.unanswered || 0,
      })
    }).finally(() => { SIMILAR_INFLIGHT.delete(cacheKey) })
    SIMILAR_INFLIGHT.set(cacheKey, { promise, startedAt: Date.now() })
    redraw()
  }

  // Attach to the search of this article and mode, also one started before the
  // tab was left.
  const pending = inflight?.promise
  useEffect(() => {
    if (!pending) return undefined
    let current = true
    pending
      .catch(e => { if (current) setFailure({ key: cacheKey, text: errorText(e) }) })
      .finally(() => { if (current) redraw() })
    return () => { current = false }
  }, [pending, cacheKey])

  // Elapsed seconds since the search started, kept as STATE updated by an
  // interval — so render stays pure (no Date.now() during render, which the
  // react-hooks purity rule rightly flags) and the label still ticks live.
  const [elapsedSec, setElapsedSec] = useState(0)
  useEffect(() => {
    if (!searchStartedAt) { setElapsedSec(0); return undefined }
    const tick = () => setElapsedSec(Math.floor((Date.now() - searchStartedAt) / 1000))
    tick()
    const t = setInterval(tick, 1000)
    return () => clearInterval(t)
  }, [searchStartedAt])

  if (!refsForRequest.length) {
    return (
      <div
        className="rounded-lg border p-4 text-center text-sm"
        style={{ borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-secondary)', color: 'var(--color-text-secondary)' }}
      >
        No reference in this check has a title, DOI or arXiv ID to compare.
      </div>
    )
  }

  return (
    <div className="space-y-2">
      {/* Segmented mode toggle: References = papers sharing this paper's
          references (bibliography overlap); Citations = papers sharing its
          citations (co-cited); Both = the union. Switching re-runs the
          matching OpenAlex query. */}
      <SegmentedControl
        semantics="tabs"
        size="sm"
        aria-label="Discovery mode"
        value={mode}
        onValueChange={(next) => { if (next !== mode) { setMode(next); setExpandedShared(null) } }}
        items={MODES.map((m) => ({ value: m.id, label: m.label }))}
      />
      <div
        className="rc-card p-3 flex items-center justify-between flex-wrap gap-2"
      >
        <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          {mode === 'references'
            ? 'Papers that share the most references with this paper, from OpenAlex.'
            : mode === 'citations'
            ? 'Papers that are most often cited together with this paper, from OpenAlex.'
            : 'Papers that share references with this paper or are cited together with it, in one list, from OpenAlex.'}
        </div>
        <button
          onClick={load}
          disabled={loading}
          className="rc-btn rc-btn-primary rc-control"
          type="button"
        >
          {loading
            ? `Searching… ${elapsedSec}s`
            : (loaded
              ? 'Refresh'
              : (mode === 'references'
                ? 'Find shared references'
                : mode === 'citations'
                ? 'Find shared citations'
                : 'Find both'))}
        </button>
      </div>

      {/* The backend reports no stages, so only the elapsed time is shown. The
          request lives at module scope and survives a tab change. */}
      {loading && (
        <div className="rc-card p-3 flex items-center gap-2 text-[13px]" role="status" style={{ color: 'var(--color-text-secondary)' }}>
          <Spinner size={14} />
          Asking OpenAlex. You can switch tabs meanwhile.
        </div>
      )}

      {error && <Notice tone="error">{error}</Notice>}

      {loaded && candidates.length === 0 && !loading && (
        <div className="rc-card p-4 text-[13px]" style={{ color: 'var(--color-text-secondary)' }}>
          {cached.knowsPaper
            ? 'OpenAlex lists no paper that overlaps with this one in this way.'
            : 'OpenAlex has no record of this paper under its title or identifier, so there is nothing to compare. This is usual for a new manuscript or a list of references on its own.'}
        </div>
      )}
      {loaded && cached.unanswered > 0 && !loading && (
        <Notice tone="warning">OpenAlex left {countLabel(cached.unanswered, 'request')} without an answer, so this list may be incomplete. Refresh to try again.</Notice>
      )}

      <div className="space-y-2">
        {candidates.map((c, idx) => {
          const url = c.semantic_scholar_url
          const arxivUrl = c.arxiv_id ? `https://arxiv.org/abs/${c.arxiv_id}` : null
          const doiUrl = c.doi ? `https://doi.org/${c.doi}` : null
          // R20 — per-row provenance: a link to the real source record the
          // candidate was resolved from (OpenAlex Work or its DOI). Mirrors
          // GapFinder's OpenAlex link. Real data only — no provenance link
          // is rendered when neither identifier is present.
          const openalexUrl = c.openalex_id ? `https://openalex.org/${c.openalex_id}` : null
          const provenanceHref = openalexUrl || doiUrl
          const provenanceLabel = openalexUrl ? 'OpenAlex record' : 'DOI'
          // Cites/refs rows have no S2 paperId, so fall back to a stable
          // composite key (openalex id / doi / index) to avoid React key
          // collisions on the null paperId. (The shared-refs expand toggle
          // only renders for similar-mode rows, which always carry a
          // paperId, so its state key stays c.paperId below.)
          const rowKey = c.paperId || c.openalex_id || c.doi || `row-${idx}`
          return (
            <div key={rowKey} className="rc-card p-3">
              <div className="flex items-start justify-between gap-2 flex-wrap">
                <div className="flex-1 min-w-0">
                  <div className="font-medium truncate" style={{ color: 'var(--color-text-primary)' }}>
                    {c.title || 'No title on record'}
                  </div>
                  <div className="text-xs mt-0.5" style={{ color: 'var(--color-text-secondary)' }}>
                    {(c.authors || []).slice(0, 3).join(', ')}
                    {(c.authors || []).length > 3 ? ', et al.' : ''}
                    {c.year ? ` · ${c.year}` : ''}
                    {c.shared_with_source
                      ? (c.relation === 'citation'
                        ? ` · co-cited ×${c.shared_with_source}`
                        : ` · shares ${c.shared_with_source} ref${c.shared_with_source === 1 ? '' : 's'}`)
                      : ''}
                  </div>
                  <div className="text-xs mt-0.5 flex flex-wrap gap-1">
                    {(c.sources || []).map((s) => (
                      <span
                        key={s}
                        className="px-1.5 py-0.5 rounded"
                        style={{
                          background: 'var(--color-bg-tertiary)',
                          color: 'var(--color-text-secondary)',
                          border: '1px solid var(--color-border)',
                        }}
                      >
                        {s === 'semantic_scholar' ? 'S2' : s === 'openalex' ? 'OpenAlex' : s === 'web' ? 'Web' : s === 'llm' ? 'LLM' : s}
                      </span>
                    ))}
                    {/* R20 — provenance link to the real resolved source
                        record (OpenAlex Work, falling back to DOI). Lets the
                        user verify the candidate isn't AI-generated. Real
                        data only: rendered only when an identifier exists. */}
                    {provenanceHref && (
                      <a
                        href={provenanceHref}
                        onClick={(e) => {
                          if (typeof window !== 'undefined' && window.__TAURI_INTERNALS__) {
                            e.preventDefault()
                            openExternal(provenanceHref)
                          }
                        }}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="px-1.5 py-0.5 rounded underline"
                        style={{
                          color: 'var(--color-link)',
                          border: '1px solid var(--color-border)',
                          background: 'var(--color-bg-primary)',
                        }}
                        title={openalexUrl
                          ? 'Open the OpenAlex record of this paper'
                          : 'Open this paper through its DOI'}
                      >
                        {provenanceLabel}
                      </a>
                    )}
                    {/* Relation chip: in References / Citations / Both mode each
                        candidate is tagged by HOW it overlaps the source —
                        sharing references (Shared refs) or sharing citations
                        / being co-cited (Shared cites). The chip is CLICKABLE
                        and expands the actual shared-works detail beneath the
                        row (which references it shares, or which works it is
                        co-cited with) — restoring the "see WHICH shared works"
                        view that the count-only rework had dropped. */}
                    {(c.relation === 'reference' || c.relation === 'citation') && (() => {
                      const sharedN = c.shared_with_source || 0
                      const expanded = expandedShared === rowKey
                      const isRef = c.relation === 'reference'
                      return (
                        <button
                          type="button"
                          onClick={() => setExpandedShared(expanded ? null : rowKey)}
                          className="px-1.5 py-0.5 rounded"
                          aria-expanded={expanded}
                          style={{ background: 'var(--color-bg-tertiary)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border)' }}
                          title={isRef
                            ? `Shares references with this paper — their bibliographies overlap${sharedN ? ` (${sharedN} shared)` : ''}. Click to see which works.`
                            : `Shares citations with this paper — they are co-cited together${sharedN ? ` (×${sharedN})` : ''}. Click to see the co-citing works.`}
                        >
                          {isRef ? 'Shared refs' : 'Shared cites'}
                          {' '}
                          <Icon name={expanded ? 'chevron-up' : 'chevron-down'} size={12} className="inline" />
                        </button>
                      )
                    })()}
                    {/* Reference-overlap chip — the user's primary signal.
                        Shows "85% shared refs (17/20)" when the candidate
                        cites 17 of the input's 20 references. */}
                    {/* Always show the shared-refs chip so the user
                        knows the overlap pass ran for every candidate.
                        Three visible states:
                          - count > 0: clickable "% shared refs (N)" — expands list
                          - count = 0 but candidate_ref_count > 0: "no shared refs"
                          - candidate_ref_count = 0: "shared refs N/A" (couldn't fetch)
                       */}
                    {(() => {
                      // Cites/refs candidates aren't scored for reference
                      // overlap (that signal belongs to the Similar path),
                      // so don't render the "shared refs N/A" noise for them.
                      if (c.relation === 'reference' || c.relation === 'citation') return null
                      const sharedN = c.shared_refs_count || 0
                      const candRefs = c.candidate_ref_count || 0
                      if (sharedN > 0) {
                        return (
                          <button
                            onClick={() => setExpandedShared(expandedShared === rowKey ? null : rowKey)}
                            className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                            title={`Click to see which references are shared. Cites ${sharedN} of the input paper's references` +
                              (candRefs ? ` (out of ${candRefs} total in this paper)` : '')}
                            type="button"
                          >
                            {Math.round((c.shared_refs_pct || 0) * 100)}% shared refs ({sharedN})
                            {' '}
                            <Icon name={expandedShared === rowKey ? 'chevron-up' : 'chevron-down'} size={12} />
                          </button>
                        )
                      }
                      if (candRefs > 0) {
                        return (
                          <span
                            className="px-1.5 py-0.5 rounded"
                            style={{
                              background: 'var(--color-bg-tertiary)',
                              color: 'var(--color-text-muted)',
                              border: '1px solid var(--color-border)',
                            }}
                            title={`Overlap computed: 0 of the input paper's references appear in this candidate's ${candRefs} references.`}
                          >
                            no shared refs · 0 / {candRefs}
                          </span>
                        )
                      }
                      return (
                        <span
                          className="px-1.5 py-0.5 rounded"
                          style={{
                            background: 'var(--color-bg-tertiary)',
                            color: 'var(--color-text-muted)',
                            border: '1px solid var(--color-border)',
                          }}
                          title="Couldn't fetch this candidate's reference list — overlap not computed."
                        >
                          shared refs N/A
                        </span>
                      )
                    })()}
                    {c.was_verified ? (
                      <span
                        className="px-1.5 py-0.5 rounded"
                        style={{
                          color: 'var(--color-success)',
                          border: '1px solid var(--color-border)',
                        }}
                      >
                        {c.pre_verified ? 'Verified, in cache' : 'Verified just now'}
                        {c.times_seen > 1 ? ` ×${c.times_seen}` : ''}
                      </span>
                    ) : c.verified_status === 'unverified' ? (
                      <span
                        className="px-1.5 py-0.5 rounded"
                        style={{
                          color: 'var(--color-text-muted)',
                          border: '1px solid var(--color-border)',
                        }}
                        title="Couldn't confirm this paper against any database"
                      >
                        Unconfirmed
                      </span>
                    ) : null}
                  </div>
                  {c.reason && (
                    <div className="text-xs mt-0.5" style={{ color: 'var(--color-text-muted)' }}>
                      {c.reason}
                    </div>
                  )}
                  {/* Expanded shared-works panel. Surfaces the ACTUAL shared
                      works behind a candidate's overlap count — restoring the
                      "which papers/citations are shared" view for every mode.
                      Real-data sources, in priority order:
                        0. shared_works (R08) — the relation path's hydrated
                           real OpenAlex records for the works actually shared
                           with the source (shared references for 'reference'
                           rows, co-citing works for 'citation' rows), each
                           linked to its OpenAlex/DOI page.
                        1. shared_refs_titles — the similar/References path's
                           per-candidate list of which of THIS paper's
                           references the candidate also cites.
                        2. a relation candidate (References/Citations/Both): the
                           candidate IS the shared work; we restate the real
                           overlap count and explain the relationship without
                           fabricating titles the backend didn't return.
                      Never invents titles — when only a count is known, we say so. */}
                  {expandedShared === rowKey && Array.isArray(c.shared_works) && c.shared_works.length > 0 && (
                    <div className="mt-2 p-2 rounded text-xs"
                      style={{ background: 'var(--color-bg-tertiary)', border: '1px solid var(--color-border)' }}>
                      <div className="font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>
                        {c.relation === 'citation' ? 'Co-citing works' : 'Shared references'} ({c.shared_overlap_count || c.shared_with_source || c.shared_works.length}):
                      </div>
                      <ul className="space-y-0.5 list-disc pl-4" style={{ color: 'var(--color-text-secondary)' }}>
                        {c.shared_works.map((w, i) => {
                          const wHref = w.openalex_id ? `https://openalex.org/${w.openalex_id}` : (w.doi ? `https://doi.org/${w.doi}` : (w.url || null))
                          return (
                            <li key={w.openalex_id || w.doi || i} className="leading-snug">
                              <span>{w.title || 'Untitled work'}</span>
                              {w.year ? <span style={{ color: 'var(--color-text-muted)' }}> · {w.year}</span> : null}
                              {wHref && (
                                <a
                                  href={wHref}
                                  onClick={(e) => {
                                    if (typeof window !== 'undefined' && window.__TAURI_INTERNALS__) {
                                      e.preventDefault()
                                      openExternal(wHref)
                                    }
                                  }}
                                  target="_blank"
                                  rel="noopener noreferrer"
                                  className="ml-1 underline"
                                  style={{ color: 'var(--color-accent)' }}
                                >Open</a>
                              )}
                            </li>
                          )
                        })}
                        {(c.shared_overlap_count || 0) > c.shared_works.length && (
                          <li style={{ color: 'var(--color-text-muted)' }}>
                            …and {c.shared_overlap_count - c.shared_works.length} more
                          </li>
                        )}
                      </ul>
                    </div>
                  )}
                  {expandedShared === rowKey && Array.isArray(c.shared_refs_titles) && c.shared_refs_titles.length > 0 && (
                    <div className="mt-2 p-2 rounded text-xs"
                      style={{ background: 'var(--color-bg-tertiary)', border: '1px solid var(--color-border)' }}>
                      <div className="font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>
                        {c.relation === 'citation' ? 'Co-cited works' : 'Shared references'} ({c.shared_refs_count || c.shared_refs_titles.length}):
                      </div>
                      <ul className="space-y-0.5 list-disc pl-4" style={{ color: 'var(--color-text-secondary)' }}>
                        {c.shared_refs_titles.map((t, i) => (
                          <li key={i} className="leading-snug">{t}</li>
                        ))}
                        {(c.shared_refs_count || 0) > c.shared_refs_titles.length && (
                          <li style={{ color: 'var(--color-text-muted)' }}>
                            …and {c.shared_refs_count - c.shared_refs_titles.length} more
                          </li>
                        )}
                      </ul>
                    </div>
                  )}
                  {expandedShared === rowKey
                    && (c.relation === 'reference' || c.relation === 'citation')
                    && !(Array.isArray(c.shared_works) && c.shared_works.length > 0)
                    && !(Array.isArray(c.shared_refs_titles) && c.shared_refs_titles.length > 0) && (
                    <div className="mt-2 p-2 rounded text-xs"
                      style={{ background: 'var(--color-bg-tertiary)', border: '1px solid var(--color-border)' }}>
                      <div className="font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>
                        {c.relation === 'reference'
                          ? `Shares ${c.shared_with_source || 0} reference${(c.shared_with_source === 1) ? '' : 's'} with this paper`
                          : `Co-cited with this paper ×${c.shared_with_source || 0}`}
                      </div>
                      <div className="leading-snug" style={{ color: 'var(--color-text-secondary)' }}>
                        {c.relation === 'reference'
                          ? <>This paper appears in OpenAlex’s bibliography overlap: it cites {c.shared_with_source || 0} of the same work{(c.shared_with_source === 1) ? '' : 's'} that <span style={{  }}>{paperTitle || 'this paper'}</span> cites. Open it to inspect its full reference list.</>
                          : <>This work is referenced by {c.shared_with_source || 0} of the same paper{(c.shared_with_source === 1) ? '' : 's'} that cite <span style={{  }}>{paperTitle || 'this paper'}</span> — i.e. it is co-cited alongside this paper that many times. Open it to inspect the work.</>}
                      </div>
                      {(c.openalex_id || c.doi) && (
                        <div className="mt-1" style={{ color: 'var(--color-text-muted)' }}>
                          {c.doi ? `DOI: ${c.doi}` : `OpenAlex: ${c.openalex_id}`}
                        </div>
                      )}
                    </div>
                  )}
                </div>
                <div className="flex gap-1 flex-shrink-0">
                  {(doiUrl || arxivUrl || url) && (
                    <button
                      onClick={() => {
                        const target = doiUrl || arxivUrl || url
                        if (typeof window !== 'undefined' && window.__TAURI_INTERNALS__) {
                          openExternal(target)
                        } else {
                          window.open(target, '_blank', 'noopener,noreferrer')
                        }
                      }}
                      className="rc-btn rc-btn-outline rc-control"
                      type="button"
                    >Open</button>
                  )}
                  {onCheckPaper && (c.arxiv_id || c.doi) && (
                    <button
                      onClick={() => onCheckPaper(c.arxiv_id ? c.arxiv_id : `https://doi.org/${c.doi}`)}
                      className="rc-btn rc-btn-outline rc-control"
                      type="button"
                    >Check this too</button>
                  )}
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
