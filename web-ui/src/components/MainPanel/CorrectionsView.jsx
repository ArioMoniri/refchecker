import { useMemo, useState } from 'react'
import {
  CITATION_STYLE_DEFAULTS,
  exportReferenceAsStyle,
  downloadAsFile,
  formatIssueLine,
  applyReferenceCorrections,
  asCitedReference,
  hasReferenceCorrection,
  countLabel,
  plural,
  listCustomCitationStyles,
  saveCustomCitationStyle,
  deleteCustomCitationStyle,
} from '../../utils/formatters'
import {
  verifyReferenceInCheck,
} from '../../utils/api'
import { useStyleStore } from '../../stores/useStyleStore'
import useReferenceActions, { failureReason, patchReferenceRow } from '../../hooks/useReferenceActions'
import { useRecheckStore, useRunningRechecks } from '../../stores/useRecheckStore'
import NoReferences from './NoReferences'
import { wordDiff } from '../../utils/wordDiff'
import { useCheckStore } from '../../stores/useCheckStore'
import { computeReferenceStats, getEffectiveReferenceStatus, isFinalUnverified, titleOrLabel } from '../../utils/referenceStatus'
import { applyStyleToReference } from '../../utils/styleIssues'
import { refNumber, refRequestId } from '../../utils/referenceIdentity'
import { VERDICTS, getVerdict } from '../../utils/verdicts'
import EmptyState from '../common/EmptyState'
import Icon from '../common/Icon'
import Notice from '../common/Notice'
import StatusMark from '../common/StatusMark'
import { useConfirm } from '../common/useConfirm'

/**
 * The verdicts the Summary panel can filter by.
 * Used only for per-row badges — the actual selected filter set lives
 * in useCheckStore.statusFilter so the Summary chips drive both tabs.
 */
const CATEGORIES = ['error', 'warning', 'unverified', 'hallucination', 'suggestion']

function classifyReference(ref, isCheckComplete) {
  // Use the same single-category resolver the References list and the
  // Summary chip counts use, so a ref with both an error and a warning
  // is counted as an error in both places — not as both. The Set return
  // type stays for backward compatibility with the filter/badge code.
  const tags = new Set()
  const status = getEffectiveReferenceStatus(ref, isCheckComplete)
  if (status === 'error') tags.add('error')
  else if (status === 'warning') tags.add('warning')
  else if (status === 'suggestion') tags.add('suggestion')
  else if (status === 'unverified' && !isFinalUnverified(ref)) tags.add('unverified')
  else if (status === 'hallucinated' || status === 'hallucination') tags.add('hallucination')
  // Hallucination is an extra signal that can co-exist with errors when the
  // verifier confirms it — keep both tags so the filter can find it via
  // either chip.
  if (ref.hallucination_assessment?.verdict?.toUpperCase?.() === 'LIKELY') {
    tags.add('hallucination')
  }
  return tags
}

function DiffSide({ ops, side, fontFamily }) {
  return (
    <pre
      className="text-xs whitespace-pre-wrap break-words m-0"
      style={{ fontFamily: fontFamily || 'inherit' }}
    >
      {ops.map((op, idx) => {
        if (op.type === 'eq') return <span key={idx}>{op.word + op.sep}</span>
        if (side === 'cited' && op.type === 'del') {
          return (
            <span key={idx} style={{
              color: 'var(--color-error)',
              textDecoration: 'line-through',
              backgroundColor: 'var(--color-error-bg)',
              padding: '0 1px',
              borderRadius: 2,
            }}>{op.word}</span>
          )
        }
        if (side === 'corrected' && op.type === 'add') {
          return (
            <span key={idx} style={{
              color: 'var(--color-success)',
              backgroundColor: 'var(--color-success-bg)',
              padding: '0 1px',
              borderRadius: 2,
            }}>{op.word}</span>
          )
        }
        if ((side === 'cited' && op.type === 'add') || (side === 'corrected' && op.type === 'del')) {
          return null
        }
        return <span key={idx}>{op.word + op.sep}</span>
      })}
    </pre>
  )
}

/** What was decided and, for an applied correction, what the new check said. */
function decisionText(decision, status) {
  if (decision.status !== 'applied') return decision.status
  if (decision.check === 'running') return 'correction applied, checking again'
  if (decision.check === 'done') return `correction applied, checked again: ${getVerdict(status).label.toLowerCase()}`
  return `correction applied, not re-checked${decision.reason ? `. ${decision.reason}` : ''}`
}

const STYLE_EXT = {
  bibtex: { ext: 'bib', mime: 'application/x-bibtex' },
  plaintext: { ext: 'txt', mime: 'text/plain' },
  apa: { ext: 'txt', mime: 'text/plain' },
  mla: { ext: 'txt', mime: 'text/plain' },
  chicago: { ext: 'txt', mime: 'text/plain' },
  ieee: { ext: 'txt', mime: 'text/plain' },
  vancouver: { ext: 'txt', mime: 'text/plain' },
  bibitem: { ext: 'tex', mime: 'application/x-tex' },
}

/**
 * Font stack matched to each citation style's printed convention.
 *
 *   APA 7 / MLA 9 / Chicago / IEEE / Vancouver / plain text → serif
 *     (every major style guide prints in Times-class fonts; using a
 *     serif here lets the user preview what the citation will look
 *     like once it lands in their document.)
 *   BibTeX / \bibitem → monospace
 *     (both are source code, not running text; rendering them in a
 *     proportional font hides field alignment.)
 */
const STYLE_FONT = {
  bibtex:    "'SF Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace",
  bibitem:   "'SF Mono', ui-monospace, SFMono-Regular, Menlo, Consolas, 'Liberation Mono', monospace",
  apa:       "'Charter', 'Iowan Old Style', 'Palatino Linotype', Palatino, 'Times New Roman', Times, Georgia, serif",
  mla:       "'Charter', 'Iowan Old Style', 'Palatino Linotype', Palatino, 'Times New Roman', Times, Georgia, serif",
  chicago:   "'Charter', 'Iowan Old Style', 'Palatino Linotype', Palatino, 'Times New Roman', Times, Georgia, serif",
  ieee:      "'Charter', 'Iowan Old Style', 'Palatino Linotype', Palatino, 'Times New Roman', Times, Georgia, serif",
  vancouver: "'Charter', 'Iowan Old Style', 'Palatino Linotype', Palatino, 'Times New Roman', Times, Georgia, serif",
  plaintext: "'Charter', 'Iowan Old Style', 'Palatino Linotype', Palatino, 'Times New Roman', Times, Georgia, serif",
}

/**
 * A correction accepted in an earlier visit. The server keeps the cited values
 * beside it, but not their verdict: that comes with the re-check after Restore.
 */
function storedDecision(ref) {
  const { cited_before_fix: cited, ...rest } = ref || {}
  if (!cited) return null
  return {
    status: 'applied', check: 'done', corrected: rest,
    original: { ...rest, ...cited, status: 'pending', errors: [], warnings: [], suggestions: [] },
  }
}

export default function CorrectionsView({ references, isCheckComplete = false, runStatus = isCheckComplete ? 'completed' : 'in_progress' }) {
  const format = useStyleStore(s => s.format)
  const setFormat = useStyleStore(s => s.setFormat)
  const styleOptions = useStyleStore(s => s.styleOptions)
  const setStyleOptions = useStyleStore(s => s.setStyleOptions)
  const [copiedKey, setCopiedKey] = useState(null)
  const [showDiff, setShowDiff] = useState(true)
  const [styleError, setStyleError] = useState(null)
  const [confirm, confirmDialog] = useConfirm()

  // Citation-style overrides + custom-style builder.
  const [showStyleCustomize, setShowStyleCustomize] = useState(false)
  const [customStyles, setCustomStyles] = useState(() => listCustomCitationStyles())
  const [newCustomStyle, setNewCustomStyle] = useState({ id: '', label: '', template: '{authors} ({year}). {title}. {venue}. {url}' })

  const refreshCustom = () => setCustomStyles(listCustomCitationStyles())
  const handleSaveCustomStyle = () => {
    const id = (newCustomStyle.id || newCustomStyle.label || '').trim().toLowerCase().replace(/[^a-z0-9_-]+/g, '-')
    if (!id || !newCustomStyle.template.trim()) {
      setStyleError('A custom style needs a name and a template.')
      return
    }
    setStyleError(null)
    saveCustomCitationStyle({ id, label: newCustomStyle.label || id, template: newCustomStyle.template })
    // Show it at once; the picker in the toolbar then lists it too.
    setFormat(`custom:${id}`, { userSelected: true })
    setNewCustomStyle({ id: '', label: '', template: '{authors} ({year}). {title}. {venue}. {url}' })
    refreshCustom()
  }
  const handleDeleteCustomStyle = async (id, label) => {
    if (!await confirm({ title: `Delete the style “${label || id}”?`, actionLabel: 'Delete style', destructive: true })) return
    deleteCustomCitationStyle(id)
    if (format === `custom:${id}`) setFormat('plaintext', { userSelected: true })
    refreshCustom()
  }
  const styleDefaults = CITATION_STYLE_DEFAULTS[format] || {}
  const effectiveOptions = {
    max_authors: styleOptions.max_authors ?? styleDefaults.max_authors,
    et_al_threshold: styleOptions.et_al_threshold ?? styleDefaults.et_al_threshold,
    include_url: styleOptions.include_url ?? styleDefaults.include_url,
  }

  // What the reader decided, per reference, keyed by the id the server knows it by:
  //   { status: 'applied', original, titles, check: 'running'|'done'|'failed', refused?, reason? }
  //   { status: 'edited', text, original?, titles? }  { status: 'rejected' }
  // `original` is the row as it was at the click. The row changes when the
  // reference is checked again, so the cited text, the correction to export and
  // Restore are all read from `original`.
  const [newDecisions, setDecisions] = useState({})
  const decisions = useMemo(() => ({
    ...Object.fromEntries((references || []).map((r, i) => [refRequestId(r, i), storedDecision(r)]).filter(([, d]) => d)),
    ...newDecisions,
  }), [references, newDecisions])
  const [editingKey, setEditingKey] = useState(null)
  const [editBuffer, setEditBuffer] = useState('')
  const [restoreError, setRestoreError] = useState(null)

  // Add / Remove / Suggest server actions — delegate to the same hook
  // the References tab uses. This gives the Corrections view the same
  // optimistic checkStore updates (so HealthBadge moves immediately),
  // the Undo stash for removed refs, and per-row busy state. Before
  // this, Remove fired a server delete and a reload but skipped the
  // optimistic update, so the badge stayed stale until the user
  // navigated away and back; Undo didn't exist at all here.
  const {
    selectedCheckId,
    busyKey,
    globalBusy,
    showAdd,
    setShowAdd,
    newRef,
    setNewRef,
    suggestFor,
    setSuggestFor,
    handleAddRef,
    handleRemoveRef,
    handleSuggestAlt,
    removedRefs,
    handleRestoreRef,
    clearRemovedRefs,
    isRemoving,
    isSuggesting,
    notice,
    clearNotice,
    reportNotStored,
  } = useReferenceActions()
  const rechecks = useRunningRechecks(selectedCheckId)

  const statusFilter = useCheckStore(s => s.statusFilter)
  const summaryActive = statusFilter.length > 0

  // Pre-filter each ref's errors/warnings against the user's selected
  // citation style — author-count "mismatches" that just reflect the
  // style's own et-al rules aren't real corrections (#19, #21). The
  // filtered refs then flow into classifyReference + the renderer so a
  // ref whose only "issue" was style-conforming et-al drops out of the
  // Corrections list entirely.
  const styleFilteredRefs = useMemo(() => {
    return (references || []).map(ref => applyStyleToReference(ref, format))
  }, [references, format])

  const categorized = useMemo(() => {
    return (styleFilteredRefs || [])
      .map((ref, i) => {
        return { ref, tags: classifyReference(ref, isCheckComplete), _decisionKey: refRequestId(ref, i) }
      })
      // Keep the row visible if EITHER the ref still has flagged tags OR
      // the user has already recorded a decision (applied / edited /
      // rejected). Otherwise applying a fix made the row vanish — the
      // user lost the affordance to undo or re-edit, and the only signal
      // that the fix landed was the health badge moving. Surfacing
      // accepted rows lets the user reset them via the per-row "Don't
      // apply" / "Reset decisions" buttons or the new "↺ Restore" button.
      .filter(({ tags, _decisionKey }) => tags.size > 0 || !!decisions[_decisionKey])
      .sort((a, b) => {
        const ai = typeof a.ref?.index === 'number' ? a.ref.index : 999999
        const bi = typeof b.ref?.index === 'number' ? b.ref.index : 999999
        return ai - bi
      })
  }, [styleFilteredRefs, isCheckComplete, decisions])

  const filtered = useMemo(() => {
    if (!summaryActive) return categorized
    return categorized.filter(({ tags }) => {
      for (const t of tags) if (statusFilter.includes(t)) return true
      return false
    })
  }, [categorized, statusFilter, summaryActive])

  const keyFor = refRequestId

  // Adding a reference back can renumber the ones after it. A decision then
  // belongs to the reference it was made for, not to whatever has its number now.
  const decisionFor = (ref, i) => {
    const d = decisions[keyFor(ref, i)]
    return d && (!d.titles || d.titles.includes(ref.title)) ? d : undefined
  }
  const render = (ref, i) => {
    try { return exportReferenceAsStyle(ref, format, i, effectiveOptions) } catch { return 'This style could not be rendered' }
  }
  const renderCorrected = (ref, i) => {
    const d = decisionFor(ref, i)
    if (d?.status === 'edited' && typeof d.text === 'string') return d.text
    return render(d?.corrected || d?.original || ref, i)
  }
  const renderCited = (ref, i) => render(asCitedReference(decisionFor(ref, i)?.original || ref), i)

  const setDecision = (k, payload) => {
    setDecisions(prev => {
      const next = { ...prev }
      if (payload === null) delete next[k]
      else next[k] = payload
      return next
    })
  }

  const updateDecision = (k, patch) => setDecisions(prev => (prev[k] ? { ...prev, [k]: { ...prev[k], ...patch } } : prev))

  // Send the values shown under "Suggested correction" and check the reference
  // again with them. Until that answer is here the reference keeps its verdict:
  // accepting a correction is not a result, so it moves no count and no score.
  // The caller has marked the reference as running, so no second request for it
  // can overtake this one.
  const checkAgain = async (k, overrides) => {
    try {
      const { data } = await verifyReferenceInCheck(selectedCheckId, k, { overrides })
      if (!data?.reference) throw new Error('The server sent no result')
      patchReferenceRow(selectedCheckId, k, () => data.reference)
      // The check may have spent tokens: refresh the usage badge now.
      window.dispatchEvent(new Event('refchecker:usage-changed'))
    } finally {
      useRecheckStore.getState().finish(selectedCheckId, k)
    }
  }
  const metadataOf = (ref) => ({
    title: ref.title ?? '',
    authors: ref.authors ?? [],
    year: ref.year ?? null,
    venue: ref.venue ?? '',
    doi: ref.doi ?? '',
    arxiv_id: ref.arxiv_id ?? '',
  })

  // Applying and restoring have two steps: what changes here at the click, for
  // every row at once, and the request, which may wait for its turn. In between
  // the row counts as running, so no other action can cross it.
  const isRunning = (k) => useRecheckStore.getState().isRunning(selectedCheckId, k)

  /** Mark the correction as applied. Returns the request to send, or null. */
  const beginApply = (ref, i) => {
    const k = keyFor(ref, i)
    const before = decisionFor(ref, i)
    if (before?.status === 'applied' || isRunning(k)) return null
    // The stored row, not the one filtered for the citation style: Restore must
    // bring back every issue it had.
    const original = before?.original || (references || []).find((r, j) => refRequestId(r, j) === k) || ref
    const corrected = applyReferenceCorrections(ref)
    setDecision(k, {
      status: 'applied', original, titles: [original.title, corrected.title], check: selectedCheckId ? 'running' : 'failed',
    })
    if (!selectedCheckId) return null
    useRecheckStore.getState().start(selectedCheckId, k)
    return async () => {
      try {
        await checkAgain(k, metadataOf(corrected))
        updateDecision(k, { check: 'done' })
      } catch (e) {
        if (await reportNotStored(e, original.title)) { setDecision(k, null); return }
        // Without an answer the server may still store the correction.
        updateDecision(k, { check: 'failed', refused: !!e?.response, reason: failureReason(e) })
      }
    }
  }

  /** Put the cited values and their verdict back here. Returns the request that does so on the server, or null. */
  const beginRestore = (ref, i) => {
    const k = keyFor(ref, i)
    const decision = decisionFor(ref, i)
    if (isRunning(k)) return null
    setDecision(k, null)
    if (!decision?.original) return null
    patchReferenceRow(selectedCheckId, k, () => decision.original)
    if (!selectedCheckId || decision.refused) return null
    useRecheckStore.getState().start(selectedCheckId, k)
    return async () => {
      try {
        await checkAgain(k, metadataOf(decision.original))
      } catch (e) {
        if (await reportNotStored(e, decision.original.title)) return
        setRestoreError(`The cited values are back on this screen, but the server may still have the correction. ${failureReason(e)}`.trim())
      }
    }
  }

  // Four at a time, so a long list does not flood the sources.
  const send = async (requests) => {
    const queue = requests.filter(Boolean)
    const worker = async () => {
      while (queue.length) await queue.shift()()
    }
    await Promise.all([worker(), worker(), worker(), worker()])
  }

  const applyFix = (ref, i) => send([beginApply(ref, i)])
  const restoreOriginal = (ref, i) => send([beginRestore(ref, i)])
  const rejectCorrection = (ref, i) => {
    const k = keyFor(ref, i)
    if (isRunning(k)) return
    const restore = beginRestore(ref, i)
    setDecision(k, { status: 'rejected' })
    send([restore])
  }

  // Only rows with something to apply: a reference nobody could verify has no
  // found values, and an edited one already has the reader's own text.
  const applicable = filtered
    .map(({ ref }, i) => ({ ref, i }))
    .filter(({ ref, i }) => (
      !['applied', 'edited'].includes(decisionFor(ref, i)?.status) && hasReferenceCorrection(ref) && !rechecks.isRunning(keyFor(ref, i))
    ))
  const applyAllVisible = () => send(applicable.map(({ ref, i }) => beginApply(ref, i)))
  // Not while any of them is being checked: its answer would undo the reset.
  const resetDecisions = () => {
    if (rechecks.any) return
    const restores = categorized.map(({ ref }, i) => beginRestore(ref, i))
    setDecisions({})
    send(restores)
  }

  const startEditing = (k, currentText) => {
    setEditingKey(k); setEditBuffer(currentText)
  }
  const saveEdit = (k) => {
    // An edit of an applied correction keeps the way back to the cited values.
    setDecisions(prev => {
      const { original, titles, refused } = decisions[k] || {}
      return { ...prev, [k]: { status: 'edited', text: editBuffer, ...(original ? { original, titles, refused } : {}) } }
    })
    setEditingKey(null); setEditBuffer('')
  }
  const cancelEdit = () => { setEditingKey(null); setEditBuffer('') }

  // Font matched to the citation style (serif for narrative styles,
  // monospace for BibTeX/\bibitem). Applied to both diff sides + the
  // edit textarea so the preview matches what'll land in the document.
  const styleFont = STYLE_FONT[format] || 'inherit'
  const isMonoStyle = format === 'bibtex' || format === 'bibitem'

  // In reference order, and whatever filter is on: the button counts them all.
  const acceptedRefs = categorized
    .map(({ ref }, i) => ({ ref, i }))
    .filter(({ ref, i }) => ['applied', 'edited'].includes(decisionFor(ref, i)?.status))

  const acceptedText = acceptedRefs.map(({ ref, i }) => renderCorrected(ref, i)).join('\n\n')

  const copy = async (key, text) => {
    try {
      await navigator.clipboard.writeText(text)
      setCopiedKey(key)
      setTimeout(() => setCopiedKey((k) => (k === key ? null : k)), 1500)
    } catch { /* clipboard may be unavailable in some WebView contexts */ }
  }

  const exportChangedList = () => {
    if (acceptedRefs.length === 0) return
    const { ext, mime } = STYLE_EXT[format] || STYLE_EXT.plaintext
    const filename = `refchecker-corrections-applied-${new Date().toISOString().slice(0,10)}.${ext}`
    downloadAsFile(acceptedText, filename, mime)
  }

  const withoutResult = computeReferenceStats(references, isCheckComplete)?.withoutResult || 0
  if (categorized.length === 0) {
    // A run that stopped before saving anything has shown nothing about the
    // document: say so in the words of the References tab.
    if (!references?.length && (runStatus === 'cancelled' || runStatus === 'error')) return <NoReferences runStatus={runStatus} />
    return (
      <div className="rc-card">
        {isCheckComplete && (withoutResult > 0 || !references?.length) ? (
          <EmptyState title="No corrections to show">
            {withoutResult > 0
              ? `${countLabel(withoutResult, 'reference')} ${plural(withoutResult, 'has', 'have')} no result, so nothing can be said about ${plural(withoutResult, 'it', 'them')}. The others have no issue to correct in this citation style.`
              : 'This check has no references.'}
          </EmptyState>
        ) : isCheckComplete ? (
          <EmptyState title="No corrections needed">
            No checked reference has an issue to correct in this citation style.
          </EmptyState>
        ) : (
          <EmptyState title="No corrections yet">
            Corrections appear here as references are checked.
          </EmptyState>
        )}
      </div>
    )
  }

  const appliedCount = Object.values(decisions).filter(d => d.status === 'applied' || d.status === 'edited').length
  const rejectedCount = Object.values(decisions).filter(d => d.status === 'rejected').length

  return (
    <div className="space-y-3">
      {confirmDialog}
      {notice && !notice.refId && <Notice tone={notice.tone} className="rc-notice-pinned" onDismiss={clearNotice}>{notice.text}</Notice>}
      {restoreError && <Notice tone="error" onDismiss={() => setRestoreError(null)}>{restoreError}</Notice>}
      {/* Toolbar */}
      <div className="p-3 rc-card space-y-2">
        <div className="flex items-center justify-between flex-wrap gap-2">
          <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            <strong style={{ color: 'var(--color-text-primary)' }}>{filtered.length}</strong>{' '}
            of {categorized.length} flagged shown
            {' · '}
            <span>{appliedCount} applied</span>
            {' · '}
            <span>{rejectedCount} rejected</span>
            {summaryActive && (
              <span className="ml-1">· filtered by {statusFilter.join(', ')} in the Summary</span>
            )}
          </div>
          <div className="flex items-center gap-2 flex-wrap">
            <label className="text-xs flex items-center gap-1" style={{ color: 'var(--color-text-secondary)' }}>
              <input type="checkbox" checked={showDiff} onChange={(e) => setShowDiff(e.target.checked)} />
              Highlight diff
            </label>
            <button
              onClick={() => setShowStyleCustomize(v => !v)}
              className="rc-btn rc-btn-outline rc-control"
              aria-expanded={showStyleCustomize}
              title="Tune authors / URL / build a custom style"
            >
              {showStyleCustomize ? 'Hide style options' : 'Customize style'}
            </button>
          </div>
        </div>

        {showStyleCustomize && (
          <div
            className="rounded-md border p-3 mt-2 text-xs space-y-2"
            style={{ borderColor: 'var(--color-border)', background: 'var(--color-bg-tertiary)' }}
          >
            {!format.startsWith('custom:') && (
              <div className="flex flex-wrap items-center gap-3">
                <label className="flex items-center gap-1">
                  Max authors:
                  <input
                    type="number" min="1" max="50"
                    value={effectiveOptions.max_authors ?? ''}
                    placeholder={String(styleDefaults.max_authors ?? '')}
                    onChange={(e) => setStyleOptions({ ...styleOptions, max_authors: e.target.value ? parseInt(e.target.value, 10) : null }, { userSelected: true })}
                    className="rc-input"
                    style={{ width: 64, height: 28 }}
                  />
                </label>
                <label className="flex items-center gap-1">
                  Use et al. when ≥
                  <input
                    type="number" min="2" max="50"
                    value={effectiveOptions.et_al_threshold ?? ''}
                    placeholder={String(styleDefaults.et_al_threshold ?? '')}
                    onChange={(e) => setStyleOptions({ ...styleOptions, et_al_threshold: e.target.value ? parseInt(e.target.value, 10) : null }, { userSelected: true })}
                    className="rc-input"
                    style={{ width: 64, height: 28 }}
                  />
                  authors
                </label>
                <label className="flex items-center gap-1">
                  <input
                    type="checkbox"
                    checked={effectiveOptions.include_url !== false}
                    onChange={(e) => setStyleOptions({ ...styleOptions, include_url: e.target.checked }, { userSelected: true })}
                  />
                  Include URL
                </label>
                <button
                  onClick={() => setStyleOptions({}, { userSelected: true })}
                  className="ml-auto underline"
                  style={{ color: 'var(--color-text-muted)' }}
                >Reset to style defaults</button>
              </div>
            )}

            <details className="mt-1">
              <summary className="cursor-pointer" style={{ color: 'var(--color-text-secondary)' }}>
                New custom style from a template
              </summary>
              <div className="mt-2 space-y-2">
                <div className="flex gap-2 flex-wrap">
                  <input
                    placeholder="Name (e.g. 'Lancet')"
                    value={newCustomStyle.label}
                    onChange={(e) => setNewCustomStyle({ ...newCustomStyle, label: e.target.value })}
                    className="rc-input flex-1 min-w-[160px]"
                    aria-label="Style name"
                  />
                  <button
                    onClick={handleSaveCustomStyle}
                    type="button"
                    className="rc-btn rc-btn-form rc-btn-secondary rc-control"
                  >Save style</button>
                </div>
                <textarea
                  rows={2}
                  value={newCustomStyle.template}
                  onChange={(e) => setNewCustomStyle({ ...newCustomStyle, template: e.target.value })}
                  className="rc-textarea font-mono"
                  aria-label="Style template"
                  style={{ fontSize: 12 }}
                />
                {styleError && <p role="alert" style={{ color: 'var(--color-error)' }}>{styleError}</p>}
                <div style={{ color: 'var(--color-text-muted)' }}>
                  Placeholders: <code>{'{authors}'}</code> <code>{'{title}'}</code> <code>{'{year}'}</code> <code>{'{venue}'}</code> <code>{'{doi}'}</code> <code>{'{arxiv_id}'}</code> <code>{'{url}'}</code> <code>{'{index}'}</code>
                </div>
              </div>
            </details>

            {customStyles.length > 0 && (
              <div className="flex flex-wrap gap-1.5 mt-1">
                {customStyles.map(s => (
                  <span
                    key={s.id}
                    className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full"
                    style={{ background: 'var(--color-bg-primary)', border: '1px solid var(--color-border)', color: 'var(--color-text-secondary)' }}
                  >
                    {s.label || s.id}
                    <button
                      onClick={() => handleDeleteCustomStyle(s.id, s.label)}
                      type="button"
                      style={{ color: 'var(--color-error)' }}
                      aria-label={`Delete style ${s.label || s.id}`}
                      title="Delete this custom style"
                    ><Icon name="close" size={12} /></button>
                  </span>
                ))}
              </div>
            )}
          </div>
        )}

        <div className="flex items-center gap-2 flex-wrap">
          <button onClick={applyAllVisible} disabled={applicable.length === 0}
            title={applicable.length === 0 ? 'No shown reference has a correction to apply' : 'Apply every shown correction and check those references again'}
            className="rc-btn rc-control rc-btn-primary"
            type="button"
          >Apply all visible</button>
          <button onClick={resetDecisions} disabled={appliedCount + rejectedCount === 0 || rechecks.any}
            title={rechecks.any ? 'Available when no reference is being checked again' : 'Put the cited values back and forget every decision'}
            className="rc-btn rc-control rc-btn-outline"
            type="button"
          >Reset decisions</button>
          <button onClick={() => copy('__applied__', acceptedText)} disabled={appliedCount === 0}
            className="rc-btn rc-control rc-btn-outline"
            type="button"
          >{copiedKey === '__applied__' ? 'Copied' : 'Copy applied'}</button>
          <button onClick={exportChangedList} disabled={appliedCount === 0}
            className="rc-btn rc-control rc-btn-outline"
            type="button"
            title="Download just the corrections you applied, in the selected style"
          >Export changed list ({appliedCount})</button>
          <button onClick={() => setShowAdd(v => !v)} disabled={!selectedCheckId}
            className="rc-btn rc-control rc-btn-outline"
            type="button"
            title="Add a new reference to this check"
          ><Icon name="plus" size={14} /> Add reference</button>
        </div>
      </div>

      {showAdd && (
        <div className="p-3 rc-card space-y-2">
          <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            The reference is added to this check and verified right away.
          </div>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
            <input type="text" aria-label="Title" placeholder="Title" value={newRef.title} onChange={(e) => setNewRef({ ...newRef, title: e.target.value })} className="rc-input" />
            <input type="text" aria-label="Authors" placeholder="Authors (comma-separated)" value={newRef.authors} onChange={(e) => setNewRef({ ...newRef, authors: e.target.value })} className="rc-input" />
            <input type="number" aria-label="Year" placeholder="Year" value={newRef.year} onChange={(e) => setNewRef({ ...newRef, year: e.target.value })} className="rc-input" />
            <input type="text" aria-label="DOI" placeholder="DOI (10.xxxx/xxxx)" value={newRef.doi} onChange={(e) => setNewRef({ ...newRef, doi: e.target.value })} className="rc-input" />
            <input type="text" aria-label="arXiv ID" placeholder="arXiv ID" value={newRef.arxiv_id} onChange={(e) => setNewRef({ ...newRef, arxiv_id: e.target.value })} className="rc-input" />
          </div>
          <div className="flex gap-2">
            <button onClick={() => handleAddRef()} disabled={busyKey === '__add__'}
              className="rc-btn rc-control rc-btn-primary"
              type="button"
            >{busyKey === '__add__' ? 'Adding…' : 'Save reference'}</button>
            <button onClick={() => setShowAdd(false)} className="rc-btn rc-btn-outline rc-control" type="button"
            >Cancel</button>
          </div>
        </div>
      )}

      {/* Undo strip — appears after the user removes a ref from this
          tab. Mirrors the strip in the References tab so the same
          stash is visible regardless of which view did the remove. */}
      {removedRefs && removedRefs.length > 0 && (
        <div
          className="px-3 py-2 rounded-lg border text-xs flex items-center gap-2 flex-wrap"
          style={{
            borderColor: 'var(--color-border)',
            background: 'var(--color-bg-tertiary)',
            color: 'var(--color-text-secondary)',
          }}
        >
          <span style={{ fontWeight: 500 }}>
            Removed ({removedRefs.length})
          </span>
          <span style={{ color: 'var(--color-text-muted)' }}>
            Choose one to put it back and verify it again.
          </span>
          <div className="flex flex-wrap gap-1.5 ml-auto">
            {removedRefs.slice(0, 6).map(snap => {
              const label = (snap.title || snap.doi || snap.arxiv_id || '(untitled)').toString()
              const short = label.length > 48 ? `${label.slice(0, 48)}…` : label
              return (
                <button
                  key={snap._stashKey}
                  onClick={() => handleRestoreRef(snap)}
                  disabled={!!globalBusy}
                  className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                  title={`Undo remove: ${label}`}
                >
                  <Icon name="undo" size={12} /> {short}
                </button>
              )
            })}
            {removedRefs.length > 6 && (
              <span style={{ color: 'var(--color-text-muted)' }}>
                +{removedRefs.length - 6} more
              </span>
            )}
            <button
              onClick={clearRemovedRefs}
              className="rc-btn rc-btn-sm rc-btn-ghost rc-control"
              title="Discard the undo list"
            >
              Clear
            </button>
          </div>
        </div>
      )}

      {/* Rows */}
      <div className="space-y-2">
        {filtered.map(({ ref, tags }, i) => {
          const key = keyFor(ref, i)
          const decision = decisionFor(ref, i)
          const checking = rechecks.isRunning(key)
          const hasFix = decision?.status === 'applied' || hasReferenceCorrection(ref)
          const correctedStr = renderCorrected(ref, i)
          const citedStr = renderCited(ref, i)
          const ops = showDiff && decision?.status !== 'edited' ? wordDiff(citedStr, correctedStr) : null
          const tagBadges = CATEGORIES.filter(id => tags.has(id))

          const decisionTint =
            decision?.status === 'applied' ? 'var(--color-success-bg)' :
            decision?.status === 'rejected' ? 'var(--color-bg-tertiary)' :
            decision?.status === 'edited' ? 'var(--color-accent-muted)' :
            'transparent'

          return (
            <div key={key} tabIndex={-1} data-correction-title={ref.title || ''}
              className="rc-card overflow-hidden"
            >
              <div className="px-3 py-1.5 text-xs flex items-center justify-between gap-2 flex-wrap"
                style={{
                  backgroundColor: 'var(--color-bg-tertiary)',
                  color: 'var(--color-text-secondary)',
                  borderBottom: '1px solid var(--color-border)',
                }}>
                <div className="flex items-center gap-2 min-w-0">
                  <span style={{ color: 'var(--color-text-primary)', fontWeight: 500 }} className="truncate" title={ref.title || undefined}>
                    [{refNumber(ref, i)}] {titleOrLabel(ref)}
                  </span>
                  <div className="flex items-center gap-2 flex-shrink-0">
                    {tagBadges.map(id => (
                      <span key={id} className="inline-flex items-center gap-1 text-xs" style={{ color: VERDICTS[id].color }}>
                        <StatusMark status={id} size={14} decorative /> {VERDICTS[id].label}
                      </span>
                    ))}
                    {decision && (
                      <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>· {decisionText(decision, getEffectiveReferenceStatus(ref, isCheckComplete))}</span>
                    )}
                    {checking && decision?.check !== 'running' && (
                      <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>· checking again</span>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-1 flex-wrap">
                  {hasFix && (
                    <button onClick={() => applyFix(ref, i)} disabled={checking}
                      className="rc-btn rc-btn-sm rc-btn-outline rc-control rc-toggle" aria-pressed={decision?.status === 'applied'}
                      type="button"
                    >Apply fix</button>
                  )}
                  {(hasFix || decision) && (
                    <button onClick={() => rejectCorrection(ref, i)} disabled={checking}
                      className="rc-btn rc-btn-sm rc-btn-outline rc-control rc-toggle" aria-pressed={decision?.status === 'rejected'}
                      type="button"
                    >Don't apply</button>
                  )}
                  <button onClick={() => startEditing(key, correctedStr)} disabled={checking}
                    className="rc-btn rc-btn-sm rc-btn-outline rc-control rc-toggle" aria-pressed={editingKey === key}
                    type="button"
                  >Edit</button>
                  <button onClick={() => copy(key, correctedStr)}
                    className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                    type="button"
                  >{copiedKey === key ? 'Copied' : 'Copy'}</button>
                  {(decision?.status === 'applied' || decision?.status === 'edited') && (
                    <button onClick={() => restoreOriginal(ref, i)} disabled={checking}
                      className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                      type="button"
                      title={!decision.original ? 'Discard your edit' : 'Put the cited values back and check the reference again'}
                    ><Icon name="undo" size={12} /> Restore</button>
                  )}
                  {tags.has('hallucination') && (() => {
                    const ident = key
                    const suggesting = isSuggesting(ident)
                    const disabled = suggesting || !!globalBusy || !selectedCheckId
                    return (
                      <button onClick={() => handleSuggestAlt(ref, i)} disabled={disabled}
                        className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                        type="button"
                        title="Search Semantic Scholar for real papers matching this title"
                      >{suggesting ? 'Searching' : 'Suggest alternative'}</button>
                    )
                  })()}
                  {(() => {
                    const ident = key
                    const removing = isRemoving(ident)
                    const disabled = removing || !!globalBusy || !selectedCheckId
                    return (
                      <button onClick={() => handleRemoveRef(ref, i)} disabled={disabled}
                        className="rc-btn rc-btn-sm rc-btn-danger rc-control"
                        type="button"
                        title="Drop this reference from the check (counters update live)"
                      >{removing ? 'Removing' : 'Remove'}</button>
                    )
                  })()}
                </div>
              </div>

              {notice?.refId === key && <Notice tone={notice.tone} className="m-3" onDismiss={clearNotice}>{notice.text}</Notice>}
              {suggestFor?.ref_id === key && (
                <div role="status" className="p-3 border-b space-y-2">
                  <div className="flex items-center justify-between flex-wrap gap-2">
                    <div className="text-xs font-medium" style={{ color: 'var(--color-text-primary)' }}>
                      Real-paper candidates for the flagged reference
                      <span style={{ color: 'var(--color-text-secondary)' }}> (top {suggestFor.candidates.length})</span>
                    </div>
                    <button onClick={() => setSuggestFor(null)} className="rc-iconbtn rc-iconbtn-sm rc-control" type="button" aria-label="Close suggestions" title="Close suggestions"><Icon name="close" size={14} /></button>
                  </div>
                  {suggestFor.candidates.length === 0 ? (
                    <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                      No matching paper was found. The cited title may be too generic, or the work may not be in the indexes searched (Semantic Scholar and Crossref).
                    </div>
                  ) : (
                    <div className="space-y-1">
                      {suggestFor.candidates.map((c, j) => (
                        <div key={j} className="flex items-start justify-between gap-2 p-2 rounded border"
                          style={{ borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-primary)' }}>
                          <div className="flex-1 min-w-0">
                            <div className="text-sm font-medium" style={{ color: 'var(--color-text-primary)' }}>{c.title}</div>
                            <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                              {(c.authors || []).slice(0, 4).join(', ')}{(c.authors || []).length > 4 ? ', et al.' : ''}
                              {c.year ? ` · ${c.year}` : ''}{c.doi ? ` · ${c.doi}` : ''}{c.source ? ` · ${{ semantic_scholar: 'Semantic Scholar', crossref: 'Crossref', llm: 'suggested by the language model' }[c.source] || c.source}` : ''}
                            </div>
                          </div>
                          {c.url && (
                            <a href={c.url} target="_blank" rel="noreferrer"
                              className="text-xs flex-shrink-0">
                              Open
                            </a>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}

              <div className="grid grid-cols-1 md:grid-cols-2" style={{ backgroundColor: decisionTint }}>
                <div className="p-3" style={{ minWidth: 0 }}>
                  <div className="text-xs mb-1" style={{ color: 'var(--color-text-secondary)' }}>
                    As cited
                  </div>
                  <div style={{ color: 'var(--color-text-primary)' }}>
                    {ops ? <DiffSide ops={ops} side="cited" fontFamily={styleFont} /> : (
                      <pre className="text-xs whitespace-pre-wrap break-words m-0" style={{ fontFamily: styleFont }}>{citedStr}</pre>
                    )}
                  </div>
                  {(ref.errors || []).length > 0 && (
                    <ul className="mt-2 text-xs list-disc list-inside">
                      {(ref.errors || []).slice(0, 4).map((e, j) => (
                        // "Could not be verified" is not an error, so it is not red.
                        <li key={j} style={{ color: e?.error_type === 'unverified' ? 'var(--color-text-secondary)' : 'var(--color-error)' }}>{formatIssueLine(e)}</li>
                      ))}
                    </ul>
                  )}
                  {ref.unverified_reason && tags.has('unverified') && (
                    <div className="mt-2 text-[11px]" style={{ color: 'var(--color-text-secondary)' }}>{ref.unverified_reason}</div>
                  )}
                </div>
                <div className="p-3" style={{ borderLeft: '1px solid var(--color-border)', minWidth: 0 }}>
                  <div className="text-xs mb-1 flex items-center gap-1" style={{ color: 'var(--color-text-secondary)' }}>
                    {hasFix || decision ? 'Suggested correction' : 'No correction to suggest'}
                    {decision?.status === 'edited' && <span style={{ color: 'var(--color-accent)' }}>(edited)</span>}
                  </div>
                  {editingKey === key ? (
                    <div className="space-y-2">
                      <textarea
                        value={editBuffer}
                        onChange={(e) => setEditBuffer(e.target.value)}
                        rows={Math.min(12, Math.max(4, editBuffer.split('\n').length + 1))}
                        className={`w-full p-2 rounded text-xs ${isMonoStyle ? 'font-mono' : ''}`}
                        style={{
                          backgroundColor: 'var(--color-bg-primary)',
                          color: 'var(--color-text-primary)',
                          border: '1px solid var(--color-border)',
                          fontFamily: styleFont,
                        }}
                      />
                      <div className="flex gap-2">
                        <button onClick={() => saveEdit(key)} disabled={checking}
                          className="rc-btn rc-control rc-btn-primary"
                          type="button"
                        >Save edit</button>
                        <button onClick={cancelEdit}
                          className="rc-btn rc-control rc-btn-outline"
                          type="button"
                        >Cancel</button>
                      </div>
                    </div>
                  ) : !hasFix && decision?.status !== 'edited' ? (
                    <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                      No source gave other values for this reference, so there is nothing to apply. Use Edit to correct it yourself.
                    </p>
                  ) : (
                    <div className="p-2 rounded" style={{
                      backgroundColor: 'var(--color-bg-primary)',
                      color: 'var(--color-text-primary)',
                    }}>
                      {ops ? <DiffSide ops={ops} side="corrected" fontFamily={styleFont} /> : (
                        <pre className="text-xs whitespace-pre-wrap break-words m-0" style={{ fontFamily: styleFont }}>{correctedStr}</pre>
                      )}
                    </div>
                  )}
                  {/* "Source:" link removed in v0.7.25 — it surfaces the
                      verifier database URL which isn't a correction in
                      its own right. Users found it redundant noise on
                      the corrections card. The same URL still appears
                      in the References tab's Verification block where
                      it belongs as provenance, not as a fix to apply. */}
                </div>
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
