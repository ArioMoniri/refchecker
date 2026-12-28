import { useState, useRef, useEffect, useMemo } from 'react'
import { useCheckStore } from '../../stores/useCheckStore'
import { useStyleStore } from '../../stores/useStyleStore'
import {
  exportResultsAsMarkdown,
  exportResultsAsPlainText,
  exportResultsAsBibtex,
  exportResultsAsJsonl,
  exportResultsAsCsv,
  exportResultsAsRIS,
  referencesToZoteroItems,
  exportDiffAsMarkdown,
  exportDiffAsCsv,
  exportCorrectionsOnly,
  applyReferenceCorrections,
  asCitedReference,
  hasReferenceCorrection,
  sortReferencesForExport,
  REFERENCE_SORT_MODES,
  CITATION_STYLES,
  downloadAsFile,
  plural,
  countLabel
} from '../../utils/formatters'
import { buildReferenceSummary, getEffectiveReferenceStatus, unverifiedChipTitle } from '../../utils/referenceStatus'
import { applyStyleToReference, countHiddenByStyle } from '../../utils/styleIssues'
import { VERDICTS, verdictKey } from '../../utils/verdicts'
import { sendReferencesToZotero } from '../../utils/api'
import GlassMenu, { MenuItem, MenuSeparator } from '../common/GlassMenu'
import Icon, { Spinner } from '../common/Icon'
import StatusMark from '../common/StatusMark'

/**
 * Per-stage extraction breakdown chip — Regex / LLM / Hallucination LLM.
 *
 * Reads `stats.regex_count` / `stats.llm_count` / `stats.hallucination_llm_count`
 * (emitted by the backend in summary_update events) when present, and falls
 * back to deriving the values from `references` for older check records
 * that don't carry the new fields. Hides when we have nothing useful to
 * show (zero refs, or a cache hit where the original stage is unknown).
 */
function PerStageChip({ stats, references }) {
  const refs = Array.isArray(references) ? references : []
  const total = refs.length

  // Prefer backend-emitted counts when present (most accurate). When
  // absent (e.g. older history records, cache hits) derive from the
  // refs array on the client.
  const regex = typeof stats?.regex_count === 'number'
    ? stats.regex_count
    : (stats?.extraction_method === 'bbl' || stats?.extraction_method === 'bib' || stats?.extraction_method === 'regex' ? total : 0)
  const llm = typeof stats?.llm_count === 'number'
    ? stats.llm_count
    : (stats?.extraction_method === 'llm' ? total : 0)
  const hallucLlm = typeof stats?.hallucination_llm_count === 'number'
    ? stats.hallucination_llm_count
    : refs.filter(r => r?.hallucination_assessment?.source).length

  if (total === 0) return null
  if (regex === 0 && llm === 0 && hallucLlm === 0) return null

  return (
    <span
      className="rc-hint tabular-nums"
      title={
        "Extraction: how many references the deterministic parser " +
        "(BibTeX / .bbl / regex) handled vs the LLM extractor.\n\n" +
        "Hallucination check: how many references the LLM check ran on. " +
        "It runs only on references flagged by the pre-screen; verified " +
        "references skip this stage."
      }
    >
      Extracted by regex {regex}, LLM {llm} · Hallucination-checked {hallucLlm}
    </span>
  )
}

// Filters in display order. `noun` marks the count nouns ("1 Error" /
// "2 Errors"); filters without one describe the reference ("1 Unverified")
// and never pluralize.
const FILTERS = [
  { id: 'verified', label: 'Verified', title: (n) => `${countLabel(n, 'reference')} fully verified` },
  {
    id: 'error', label: 'Errors', noun: 'Error', always: true,
    title: (n) => (n > 0 ? `${countLabel(n, 'reference')} with ${plural(n, 'an error', 'errors')}` : 'No references with errors'),
  },
  {
    id: 'warning', label: 'Warnings', noun: 'Warning', always: true,
    title: (n) => (n > 0 ? `${countLabel(n, 'reference')} with ${plural(n, 'a warning', 'warnings')} only` : 'No references with warnings only'),
  },
  {
    id: 'suggestion', label: 'Suggestions', noun: 'Suggestion',
    title: (n) => `${countLabel(n, 'reference')} with ${plural(n, 'a suggestion', 'suggestions')} only`,
  },
  { id: 'unverified', label: 'Unverified', title: (n) => `${countLabel(n, 'reference')} could not be verified` },
  { id: 'hallucination', label: 'Likely hallucinated', title: (n) => `${countLabel(n, 'reference')} likely hallucinated` },
]

const BAR_ORDER = ['verified', 'suggestion', 'warning', 'error', 'hallucination', 'unverified',
  // No verdict yet, or none at all: named, and left as bare track.
  'unchecked', 'unknown', 'checking', 'pending']
const NO_VERDICT = ['unchecked', 'unknown', 'checking', 'pending']

/**
 * Share of references per verdict. Each reference is counted once, under the
 * status its card shows, so the parts add up to the whole.
 */
function VerdictBar({ references, isComplete }) {
  const parts = useMemo(() => {
    const counts = {}
    for (const ref of references || []) {
      const key = verdictKey(getEffectiveReferenceStatus(ref || {}, isComplete))
      counts[key] = (counts[key] || 0) + 1
    }
    return BAR_ORDER.filter(key => counts[key]).map(key => [key, counts[key]])
  }, [references, isComplete])
  const total = (references || []).length
  if (total === 0) return null
  // An empty track from the start, so the first result does not push the page down.
  if (parts.every(([key]) => key === 'pending' || key === 'checking')) return <div className="rc-verdict-bar" aria-hidden="true" />
  return (
    <div className="rc-verdict-bar" role="img" aria-label={`Share of ${countLabel(total, 'reference')} by verdict: ${parts.map(([key, n]) => `${VERDICTS[key].label} ${n}`).join(', ')}`}>
      {parts.map(([key, n]) => (
        <span key={key} style={{ width: `${(n / total) * 100}%`, background: NO_VERDICT.includes(key) ? 'transparent' : VERDICTS[key].color }} />
      ))}
    </div>
  )
}

/**
 * Stats section showing reference check summary with clickable filters
 * Compact design with refs summary and individual issue counts
 */
export default function StatsSection({ stats, isComplete, runStatus = isComplete ? 'completed' : 'in_progress', references, paperTitle, paperSource, healthBadge, usageChip }) {
  // A failed run has ended, but its list may be cut off anywhere: no export.
  const canExport = isComplete && runStatus !== 'error'
  const statusFilter = useCheckStore(s => s.statusFilter)
  const setStatusFilter = useCheckStore(s => s.setStatusFilter)
  const [showExportMenu, setShowExportMenu] = useState(false)
  const [sortMode, setSortMode] = useState('citation')
  // 'original' = export references as RefChecker saw them (the "report" view)
  // 'corrected' = apply every verifier suggestion before exporting
  // 'diff' = side-by-side original-vs-corrected listing
  const [exportMode, setExportMode] = useState('original')
  const [exportMessage, setExportMessage] = useState('')
  // "Send to Zotero" transient status: { tone: 'busy'|'ok'|'info'|'error', msg }
  const [zoteroStatus, setZoteroStatus] = useState(null)
  const zoteroTimerRef = useRef(null)

  // Clear any pending "Send to Zotero" status timer on unmount.
  useEffect(() => () => {
    if (zoteroTimerRef.current) clearTimeout(zoteroTimerRef.current)
  }, [])

  const isFilterActive = statusFilter.length > 0

  // Style-aware summary counters. When the active citation style would
  // suppress an issue (style-conforming author count, NLM venue
  // abbreviation, cosmetic-only), the issue is filtered out of the
  // counts so the chips and progress totals move on style change.
  const styleFormat = useStyleStore(s => s.format)
  const styleFilteredReferences = useMemo(() => {
    if (!Array.isArray(references) || references.length === 0) return references || []
    return references.map(r => applyStyleToReference(r, styleFormat))
  }, [references, styleFormat])

  // Suppress style-filtered issue totals from the persisted stats too —
  // otherwise the backend's stats.errors_count/warnings_count would
  // leak through buildReferenceSummary's fallback path even when the
  // derived per-ref counts say zero. Recompute totals from the
  // filtered refs.
  const styleAwareStats = useMemo(() => {
    if (!stats || !Array.isArray(styleFilteredReferences)) return stats
    let errorsCount = 0
    let warningsCount = 0
    let suggestionsCount = 0
    let refsWithErrors = 0
    let refsWithWarningsOnly = 0
    let refsWithSuggestionsOnly = 0
    for (const r of styleFilteredReferences) {
      const e = (r?.errors || []).filter(i => (i?.error_type || '').toLowerCase() !== 'unverified').length
      const w = (r?.warnings || []).length
      const s = (r?.suggestions || []).length
      errorsCount += e
      warningsCount += w
      suggestionsCount += s
      if (e > 0) refsWithErrors += 1
      else if (w > 0) refsWithWarningsOnly += 1
      else if (s > 0) refsWithSuggestionsOnly += 1
    }
    return {
      ...stats,
      errors_count: errorsCount,
      warnings_count: warningsCount,
      suggestions_count: suggestionsCount,
      refs_with_errors: refsWithErrors,
      refs_with_warnings_only: refsWithWarningsOnly,
      refs_with_suggestions_only: refsWithSuggestionsOnly,
    }
  }, [stats, styleFilteredReferences])

  const summaryCounts = useMemo(
    () => buildReferenceSummary({ stats: styleAwareStats, references: styleFilteredReferences, isComplete }),
    [styleAwareStats, styleFilteredReferences, isComplete]
  )

  // Every count is a number of REFERENCES, because clicking one filters the
  // list to those references: a reference with two errors is one item, not two.
  const counts = {
    verified: summaryCounts.references.verified,
    error: summaryCounts.references.errors,
    warning: summaryCounts.references.warnings,
    suggestion: summaryCounts.references.suggestions,
    unverified: summaryCounts.references.unverified,
    hallucination: summaryCounts.references.hallucinated,
  }
  const processedRefs = summaryCounts.processedRefs
  const totalRefs = summaryCounts.totalRefs
  const isPartial = totalRefs > 0 && processedRefs < totalRefs
  const missing = totalRefs - processedRefs
  // Added by hand to a finished run and not verified yet: the run itself was whole.
  const addedUnchecked = (references || []).filter(r => (
    String(r?.id ?? '').startsWith('manual-') && getEffectiveReferenceStatus(r, true) === 'unchecked'
  )).length
  // A finished run can lack a result for a reference that timed out. It stopped
  // early only when it was cancelled or left references waiting.
  const stopped = runStatus !== 'completed' || !references?.length || references.some(r => (
    !String(r?.id ?? '').startsWith('manual-') && /^(pending|checking|in_progress|queued|processing|started|cancelled)$/i.test(r?.status || '')
  ))
  const endedEarly = !isComplete ? null
    : runStatus === 'error'
      ? `This check failed before it finished.${isPartial ? ` ${countLabel(missing, 'reference')} ${plural(missing, 'has', 'have')} no result.` : ''}`
      : totalRefs === 0
        ? (runStatus === 'cancelled' ? 'This run stopped early, before any result was saved.' : null)
        : !isPartial ? null
          : missing <= addedUnchecked
            ? `${countLabel(missing, 'added reference')} ${plural(missing, 'has', 'have')} not been checked yet.`
            : `${stopped ? 'This run stopped early. ' : ''}${countLabel(missing, 'reference')} ${plural(missing, 'has', 'have')} no result.`
  // A likely hallucinated reference is also one nobody could verify, so it is in
  // both filters. Say so, because the counts then add up to more than the total.
  const alsoElsewhere = useMemo(() => Math.max(0, counts.unverified - (styleFilteredReferences || []).filter(
    r => getEffectiveReferenceStatus(r || {}, isComplete) === 'unverified').length), [counts.unverified, styleFilteredReferences, isComplete])
  const hiddenByStyle = useMemo(() => countHiddenByStyle(styleFilteredReferences), [styleFilteredReferences])
  const styleName = CITATION_STYLES.find(s => s.id === (styleFormat || 'plaintext'))?.label || 'the chosen citation style'

  // Base filename for exports
  const baseFilename = `refchecker-${(paperTitle || 'report').replace(/[^a-z0-9]/gi, '_').substring(0, 50)}`

  // Export handlers
  const handleExport = (format) => {
    setShowExportMenu(false)
    setExportMessage('')
    // The file says what the page shows: the same verdicts, and no issue for a
    // difference the citation style allows.
    const shown = styleFilteredReferences.map(r => ({ ...r, status: getEffectiveReferenceStatus(r, true) }))
    const sortedRefs = sortReferencesForExport(
      exportMode === 'original' ? shown.map(asCitedReference) : shown, sortMode,
    )

    // 'diff' mode short-circuits format: the menu offers only two file shapes
    // (markdown and csv) that make sense for a side-by-side report.
    if (exportMode === 'diff') {
      if (format === 'csv') {
        downloadAsFile(exportDiffAsCsv({ references: sortedRefs }), `${baseFilename}-diff.csv`, 'text/csv')
      } else {
        downloadAsFile(exportDiffAsMarkdown({ paperTitle, references: sortedRefs }), `${baseFilename}-diff.md`, 'text/markdown')
      }
      return
    }

    // 'corrected' mode rewrites each ref with the verifier's accepted
    // suggestion before formatting in the chosen style.
    const correctedRefs = exportMode === 'corrected' || exportMode === 'corrections-only'
      ? (exportMode === 'corrections-only' ? sortedRefs.filter(hasReferenceCorrection) : sortedRefs)
          .map(applyReferenceCorrections)
      : sortedRefs.map(asCitedReference)
    if (exportMode === 'corrections-only' && correctedRefs.length === 0) {
      setExportMessage('No verified corrections are available to export.')
      return
    }
    if (exportMode === 'corrections-only') {
      const fileTypes = {
        markdown: ['md', 'text/markdown'], text: ['txt', 'text/plain'],
        bibtex: ['bib', 'application/x-bibtex'], ris: ['ris', 'application/x-research-info-systems'],
        jsonl: ['jsonl', 'application/x-ndjson'], csv: ['csv', 'text/csv'],
      }
      const [extension, mime] = fileTypes[format]
      downloadAsFile(exportCorrectionsOnly(sortedRefs, format),
        `${baseFilename}-corrections-only.${extension}`, mime)
      return
    }
    const { references: perVerdict, issues } = summaryCounts
    const shownStats = {
      total_refs: totalRefs,
      refs_verified: perVerdict.verified,
      refs_with_errors: perVerdict.errors,
      refs_with_warnings_only: perVerdict.warnings,
      unverified_count: perVerdict.unverified,
      hallucination_count: perVerdict.hallucinated,
      errors_count: issues.errors,
      warnings_count: issues.warnings,
      suggestions_count: issues.suggestions,
    }
    const data = { paperTitle, paperSource, stats: shownStats, references: correctedRefs }

    switch (format) {
      case 'markdown':
        downloadAsFile(exportResultsAsMarkdown(data), `${baseFilename}.md`, 'text/markdown')
        break
      case 'text':
        downloadAsFile(exportResultsAsPlainText(data), `${baseFilename}.txt`, 'text/plain')
        break
      case 'bibtex':
        downloadAsFile(exportResultsAsBibtex(data), `${baseFilename}.bib`, 'application/x-bibtex')
        break
      case 'ris':
        downloadAsFile(exportResultsAsRIS(data), `${baseFilename}.ris`, 'application/x-research-info-systems')
        break
      case 'jsonl':
        downloadAsFile(exportResultsAsJsonl(data), `${baseFilename}.jsonl`, 'application/x-ndjson')
        break
      case 'csv':
        downloadAsFile(exportResultsAsCsv(data), `${baseFilename}.csv`, 'text/csv')
        break
    }
  }

  // Flash a transient status message next to the Export control. `sticky`
  // (errors) stays until the next action; everything else auto-clears.
  const flashZotero = (tone, msg, { sticky = false } = {}) => {
    if (zoteroTimerRef.current) clearTimeout(zoteroTimerRef.current)
    setZoteroStatus({ tone, msg })
    if (!sticky) {
      zoteroTimerRef.current = setTimeout(() => setZoteroStatus(null), 6000)
    }
  }

  // "Send to Zotero" always works on the CORRECTED bibliography — the same
  // reference list the "Corrected bibliography (verifier-fixed)" export mode
  // writes — regardless of the "What to export" selector, so a wrong as-cited
  // value is never pushed into the user's library.
  const correctedRefsForZotero = () => (
    sortReferencesForExport(styleFilteredReferences, sortMode).map(applyReferenceCorrections)
  )

  // RIS download of those same entries: the universal reference-manager
  // import path and the fallback when a live Zotero isn't reachable.
  const downloadRisFallback = (refs) => {
    downloadAsFile(exportResultsAsRIS({ references: refs }), `${baseFilename}.ris`,
      'application/x-research-info-systems')
  }

  // Map the corrected references to Zotero items and hand them to the backend
  // relay, which POSTs them to a Zotero running on this machine. If Zotero
  // isn't reachable (closed, or a remote deployment) fall back to the RIS
  // download so the click is never wasted.
  const handleSendToZotero = async () => {
    setShowExportMenu(false)
    setExportMessage('')
    if (!isComplete) return
    const refs = correctedRefsForZotero()
    const items = referencesToZoteroItems(refs)
    if (items.length === 0) {
      flashZotero('info', 'No references to send.')
      return
    }
    flashZotero('busy', `Sending ${items.length} to Zotero…`, { sticky: true })
    try {
      const { data } = await sendReferencesToZotero(items)
      if (data?.ok) {
        flashZotero('ok', data.detail || `Sent ${items.length} to Zotero.`)
      } else if (data?.connector_available === false) {
        // Zotero not running here — RIS keeps the click useful.
        downloadRisFallback(refs)
        flashZotero('info', 'Zotero not detected — downloaded .ris to import instead.')
      } else {
        downloadRisFallback(refs)
        flashZotero('error', `${data?.detail || 'Zotero save failed'} — downloaded .ris instead.`, { sticky: true })
      }
    } catch {
      // Endpoint missing (older backend) or network error → RIS fallback.
      downloadRisFallback(refs)
      flashZotero('info', 'Couldn’t reach Zotero — downloaded .ris to import instead.')
    }
  }

  return (
    <section className="rc-card rc-summary" aria-label="Summary">
      {exportMessage && <p role="status" className="text-[13px] mb-2">{exportMessage}</p>}
      {/* Header row. The right-hand controls are anchored: the left group takes
          the slack and wraps within itself, and the right group never shrinks
          or wraps to its own line. Without this, activating a filter widened
          the right group enough to wrap it below the title (where
          justify-between left-aligns it), so the Export button jumped. Items
          are top-aligned so the button also can't drift vertically when the
          left group wraps to a second line. */}
      <div className="flex items-start justify-between mb-3 gap-3">
        <div className="flex items-center gap-x-3 gap-y-1 flex-wrap min-w-0 flex-1" style={{ minHeight: 'var(--control-h)' }}>
          <h3 className="rc-section-title">Summary</h3>
          {isPartial && processedRefs > 0 && (
            <span className="rc-hint tabular-nums">{processedRefs}/{totalRefs} checked</span>
          )}
          {endedEarly && (
            <span className="text-xs" style={{ color: 'var(--color-warning)' }}>{endedEarly}</span>
          )}
          {/* A score over references nobody has checked would mean nothing. */}
          {isComplete && !isPartial && totalRefs > 0 && runStatus !== 'error' && healthBadge}
          {usageChip}
          {/* Which stage of the cascade produced the references. Hidden when
              there is no data (cache hits / pre-#11 checks). */}
          <PerStageChip stats={stats} references={references} />
        </div>
        <div className="flex items-center gap-2 flex-shrink-0">
          {isFilterActive && (
            <button
              type="button"
              onClick={() => useCheckStore.getState().clearStatusFilter()}
              className="rc-btn rc-btn-secondary rc-control min-w-0 max-w-[200px]"
              title="Clear all active filters"
            >
              {/* Capped and truncated: with four or five filters active the
                  label would otherwise crowd out the left-hand badges. */}
              <span className="truncate">
                Filtered: {statusFilter.map(id => VERDICTS[id]?.label || id).join(', ')}
              </span>
              <Icon name="close" size={14} />
            </button>
          )}
          {/* Transient "Send to Zotero" status (success / fallback / error). */}
          {zoteroStatus && (
            <span
              className="inline-flex items-center gap-1.5 text-xs max-w-[18rem]"
              style={{ color: zoteroStatus.tone === 'error' ? 'var(--color-error)' : 'var(--color-text-primary)' }}
              title={zoteroStatus.msg}
              role="status"
            >
              {zoteroStatus.tone === 'busy' && <Spinner size={14} />}
              {zoteroStatus.tone === 'ok' && <Icon name="check" size={14} />}
              {zoteroStatus.tone === 'error' && <Icon name="alert" size={14} />}
              <span>{zoteroStatus.msg}</span>
            </span>
          )}
          {/* Only enabled once the check is complete */}
          <div>
            <GlassMenu
              role="dialog"
              label="Export results"
              width={320}
              open={showExportMenu}
              onOpenChange={setShowExportMenu}
              trigger={(props) => (
                <button
                  type="button"
                  disabled={!canExport}
                  className="rc-btn rc-btn-primary rc-control"
                  title={canExport ? 'Export results' : runStatus === 'error' ? 'A failed check cannot be exported. Run it again' : 'Export available when check completes'}
                  {...props}
                >
                  <Icon name="download" size={14} />
                  <span>Export</span>
                  <Icon name="chevron-down" size={14} />
                </button>
              )}
            >
              <div className="px-2 pt-2 pb-2 space-y-2">
                <label className="block">
                  <span className="rc-label block mb-1">What to export</span>
                  <select value={exportMode} onChange={(e) => setExportMode(e.target.value)} className="rc-select">
                    <option value="original">Original bibliography (as cited)</option>
                    <option value="corrected">Corrected bibliography (verifier-fixed)</option>
                    <option value="corrections-only">Corrections only (verifier-fixed entries)</option>
                    <option value="diff">Side-by-side diff (cited vs corrected)</option>
                  </select>
                </label>
                <label className="block">
                  <span className="rc-label block mb-1">Sort</span>
                  <select value={sortMode} onChange={(e) => setSortMode(e.target.value)} className="rc-select">
                    {REFERENCE_SORT_MODES.map(m => (
                      <option key={m.id} value={m.id}>{m.label}</option>
                    ))}
                  </select>
                </label>
              </div>
              <MenuSeparator />
              <MenuItem icon={<Icon name="download" />} onClick={() => handleExport('markdown')}>Markdown (.md)</MenuItem>
              {exportMode !== 'diff' && <>
              <MenuItem icon={<Icon name="download" />} onClick={() => handleExport('text')}>Plain Text (.txt)</MenuItem>
              <MenuItem icon={<Icon name="download" />} onClick={() => handleExport('bibtex')}>BibTeX (.bib)</MenuItem>
              <MenuItem icon={<Icon name="download" />} onClick={() => handleExport('ris')} hint="For Zotero, EndNote, Mendeley, Rayyan, Papers and RefWorks">RIS (.ris)</MenuItem>
              <MenuItem
                icon={<Icon name="library" />}
                onClick={handleSendToZotero}
                hint="Always sends the corrected metadata, whatever is chosen above. Downloads the same entries as .ris if Zotero is not running on this computer."
                    >
                Send to Zotero
              </MenuItem>
              <MenuItem icon={<Icon name="download" />} onClick={() => handleExport('jsonl')}>JSONL (.jsonl)</MenuItem>
              </>}
              <MenuItem icon={<Icon name="download" />} onClick={() => handleExport('csv')}>CSV (.csv)</MenuItem>
            </GlassMenu>
          </div>
        </div>
      </div>

      <VerdictBar references={styleFilteredReferences} isComplete={isComplete} />

      {/* One toggle per verdict: the count, and the filter for it. Selecting or
          hovering changes colours only, so nothing moves under the pointer. */}
      <div className="rc-verdicts" role="group" aria-label="Filter references by verdict">
        {FILTERS.filter(f => f.id === 'verified' || f.always || counts[f.id] > 0).map(f => {
          const n = counts[f.id]
          const selected = statusFilter.includes(f.id)
          const verdict = VERDICTS[f.id]
          return (
            <button
              key={f.id}
              type="button"
              onClick={() => setStatusFilter(f.id)}
              disabled={n === 0 && f.id !== 'verified'}
              aria-pressed={selected}
              aria-label={`${n} ${f.noun ? plural(n, f.noun, f.label) : f.label}`}
              className="rc-verdict rc-control no-hover-fx"
              style={{
                borderRadius: 'var(--control-radius)',
                '--verdict': verdict.color,
                '--verdict-bg': verdict.bg,
              }}
              title={f.id === 'unverified' ? unverifiedChipTitle(summaryCounts.references) : f.title(n)}
            >
              <StatusMark status={f.id} size={16} decorative />
              <span className="rc-verdict-count">{n}</span>
              <span className="rc-verdict-label">{f.noun ? plural(n, f.noun, f.label) : f.label}</span>
            </button>
          )
        })}
        {processedRefs > 0 && <span className="rc-verdict-total">of {processedRefs}</span>}
      </div>
      {(hiddenByStyle > 0 || alsoElsewhere > 0) && (
        <p className="rc-hint mt-2">
          {alsoElsewhere > 0 && `Unverified includes ${countLabel(alsoElsewhere, 'reference')} also counted under another verdict. `}
          {hiddenByStyle > 0 && `${countLabel(hiddenByStyle, 'difference')} allowed by the citation style (${styleName}) ${plural(hiddenByStyle, 'is', 'are')} not counted; the cited and found values are on the reference.`}
        </p>
      )}
    </section>
  )
}
