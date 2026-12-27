import { useMemo, useState } from 'react'
import {
  CITATION_STYLES,
  CITATION_STYLE_DEFAULTS,
  exportReferenceAsStyle,
  downloadAsFile,
  filterIssuesForStyle,
  formatIssueLine,
  listCustomCitationStyles,
  saveCustomCitationStyle,
  deleteCustomCitationStyle,
} from '../../utils/formatters'
import {
  verifyReferenceInCheck,
} from '../../utils/api'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useStyleStore } from '../../stores/useStyleStore'
import useReferenceActions from '../../hooks/useReferenceActions'
import { wordDiff } from '../../utils/wordDiff'
import { useCheckStore } from '../../stores/useCheckStore'
import { getEffectiveReferenceStatus } from '../../utils/referenceStatus'
import { VERDICTS } from '../../utils/verdicts'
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
  else if (status === 'unverified') tags.add('unverified')
  else if (status === 'hallucinated' || status === 'hallucination') tags.add('hallucination')
  // Hallucination is an extra signal that can co-exist with errors when the
  // verifier confirms it — keep both tags so the filter can find it via
  // either chip.
  if (ref.hallucination_assessment?.verdict?.toUpperCase?.() === 'LIKELY') {
    tags.add('hallucination')
  }
  return tags
}

/** Reference shell with cited values (no corrections) for AS CITED rendering. */
function citedShell(ref) {
  return { ...ref, errors: [], warnings: [], suggestions: [], authoritative_urls: [] }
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

export default function CorrectionsView({ references, isCheckComplete = false }) {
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
    setNewCustomStyle({ id: '', label: '', template: '{authors} ({year}). {title}. {venue}. {url}' })
    refreshCustom()
  }
  const handleDeleteCustomStyle = async (id, label) => {
    if (!await confirm({ title: `Delete the style “${label || id}”?`, actionLabel: 'Delete style', destructive: true })) return
    deleteCustomCitationStyle(id)
    refreshCustom()
  }
  const styleDefaults = CITATION_STYLE_DEFAULTS[format] || {}
  const effectiveOptions = {
    max_authors: styleOptions.max_authors ?? styleDefaults.max_authors,
    et_al_threshold: styleOptions.et_al_threshold ?? styleDefaults.et_al_threshold,
    include_url: styleOptions.include_url ?? styleDefaults.include_url,
  }

  // Per-reference decision state: keyed by ref id (or fallback "ref-N").
  //   { status: 'applied' | 'rejected' | 'edited', text?: string }
  // text is only set when the user explicitly edited the correction.
  const [decisions, setDecisions] = useState({})
  const [editingKey, setEditingKey] = useState(null)
  const [editBuffer, setEditBuffer] = useState('')
  // Snapshot map: { key: { title, authors, year, venue, doi, arxiv_id } }
  // captured right before "Apply fix" overwrites the ref. Powers the
  // per-row "↺ Restore" button — replays the snapshot through the
  // /verify endpoint's `overrides` path so the ref's metadata reverts
  // and the badge moves back. Lives in component state only (lost on
  // tab unmount), which is the right granularity for an immediate-undo
  // affordance; persistent revert would need a DB-side snapshot.
  const [originalSnapshots, setOriginalSnapshots] = useState({})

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
  } = useReferenceActions()

  const statusFilter = useCheckStore(s => s.statusFilter)
  const summaryActive = statusFilter.length > 0

  // Pre-filter each ref's errors/warnings against the user's selected
  // citation style — author-count "mismatches" that just reflect the
  // style's own et-al rules aren't real corrections (#19, #21). The
  // filtered refs then flow into classifyReference + the renderer so a
  // ref whose only "issue" was style-conforming et-al drops out of the
  // Corrections list entirely.
  const styleFilteredRefs = useMemo(() => {
    return (references || []).map(ref => {
      if (!ref) return ref
      const filteredErrors = filterIssuesForStyle(ref.errors, ref, format)
      const filteredWarnings = filterIssuesForStyle(ref.warnings, ref, format)
      if (
        filteredErrors === ref.errors &&
        filteredWarnings === ref.warnings
      ) {
        return ref
      }
      return { ...ref, errors: filteredErrors, warnings: filteredWarnings }
    })
  }, [references, format])

  const categorized = useMemo(() => {
    return (styleFilteredRefs || [])
      .map((ref, i) => {
        const k = ref.id || `ref-${ref.index ?? i}`
        return { ref, tags: classifyReference(ref, isCheckComplete), _decisionKey: k }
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

  const keyFor = (ref, i) => ref.id || `ref-${ref.index ?? i}`

  const renderCorrected = (ref, i) => {
    const k = keyFor(ref, i)
    const d = decisions[k]
    if (d?.status === 'edited' && typeof d.text === 'string') return d.text
    try { return exportReferenceAsStyle(ref, format, i, effectiveOptions) } catch { return 'This style could not be rendered' }
  }
  const renderCited = (ref, i) => {
    try { return exportReferenceAsStyle(citedShell(ref), format, i, effectiveOptions) } catch { return '' }
  }

  const setDecision = (k, payload) => {
    setDecisions(prev => {
      const next = { ...prev }
      if (payload === null) delete next[k]
      else next[k] = payload
      return next
    })
  }

  // Snapshot the ref's pre-fix metadata so the "↺ Restore" button can
  // roll it back. Idempotent — the first snapshot wins, so re-applying
  // a fix doesn't overwrite the original cited values.
  const snapshotIfMissing = (k, ref) => {
    setOriginalSnapshots(prev => {
      if (prev[k]) return prev
      return {
        ...prev,
        [k]: {
          title: ref.title ?? '',
          authors: Array.isArray(ref.authors) ? [...ref.authors] : ref.authors,
          year: ref.year ?? null,
          venue: ref.venue ?? '',
          doi: ref.doi ?? '',
          arxiv_id: ref.arxiv_id ?? '',
        },
      }
    })
  }

  // When the user accepts a correction we trigger a live re-verify so
  // the badge / status updates without waiting for a full re-run.
  const applyAndReverify = async (ref, i) => {
    const k = keyFor(ref, i)
    snapshotIfMissing(k, ref)
    setDecision(k, { status: 'applied' })
    if (selectedCheckId) {
      const refIdStr = String(ref.id ?? ref.index ?? i)
      // Optimistically flip status + merge corrected metadata in BOTH
      // stores so the citation-health chip moves immediately. The
      // useHistoryStore update covers historical-view checks; the
      // useCheckStore update covers the in-progress / current-check
      // view (displayRefs prefers checkStore when isCurrentCheck, so
      // without the second call the badge stayed frozen for fresh
      // checks until reload landed).
      useHistoryStore.getState().optimisticApplyCorrection?.(refIdStr)
      useCheckStore.getState().applyCorrectionInStore?.(refIdStr)
      try {
        // Persist the correction server-side, but DO NOT force-reload the check:
        // selectCheck({force}) replaces selectedCheck and WIPES the
        // `_pre_correction` snapshots the optimistic update just set, which left
        // Reset/Restore unable to roll the badge back. The optimistic update is
        // the displayed source of truth; the authoritative state loads on the
        // next natural navigation.
        await verifyReferenceInCheck(selectedCheckId, refIdStr, { apply_correction: true })
        // NOTE (merge with upstream "Persist citation style preferences"):
        // upstream added selectCheck({force:true}) here, but that wipes the
        // _pre_correction optimistic snapshots and breaks Reset/Restore — kept
        // our optimistic-update-as-source-of-truth behaviour instead.
      } catch {
        /* re-verify is best-effort; the optimistic update stands */
      }
      // The re-verify may have spent tokens — refresh the usage badge now.
      try { window.dispatchEvent(new Event('refchecker:usage-changed')) } catch { /* no-op */ }
    }
  }

  // Roll an applied fix back to the pre-fix snapshot. Re-runs the
  // verifier against the original cited values so the badge / status
  // returns to what it was before the user accepted the fix. No-op when
  // we don't have a snapshot (e.g. user typed an edit without first
  // accepting, or the snapshot map was cleared on tab unmount).
  const restoreOriginal = async (ref, i) => {
    const k = keyFor(ref, i)
    // Roll the optimistic store mutation back NOW so the HealthBadge / list move
    // immediately. Revert BOTH stores: useCheckStore drives the current-check
    // view, useHistoryStore.selectedCheck drives the historical view — without
    // the second call the badge stayed frozen on Restore for history checks.
    const refIdForRevert = String(ref.id ?? ref.index ?? i)
    useCheckStore.getState().revertCorrectionInStore?.(refIdForRevert)
    useHistoryStore.getState().optimisticRevertCorrection?.(refIdForRevert)
    const snap = originalSnapshots[k]
    if (!snap) {
      // No snapshot — best we can do is drop the local decision so the
      // row falls back to its current (post-fix) DB state. The user
      // would need a full re-check to revert.
      setDecision(k, null)
      return
    }
    setDecision(k, null)
    if (!selectedCheckId) return
    const refIdStr = String(ref.id ?? ref.index ?? i)
    try {
      // Persist the revert server-side; no force-reload (it would wipe the
      // optimistic snapshots — see applyAndReverify).
      await verifyReferenceInCheck(selectedCheckId, refIdStr, { overrides: snap })
      // (see applyAndReverify) keep our no-force-reload behaviour so the
      // optimistic Reset/Restore snapshots survive.
    } catch {
      /* best-effort — the local decision flip already happened */
    }
    // Drop the snapshot so a subsequent Apply Fix captures a fresh one.
    setOriginalSnapshots(prev => {
      const next = { ...prev }
      delete next[k]
      return next
    })
  }

  // "Don't apply": if this row was already optimistically applied/edited, roll
  // the correction back in BOTH stores so the HealthBadge drops again — then
  // mark it rejected. Without the rollback the badge stayed inflated after the
  // user changed their mind.
  const rejectCorrection = (ref, i, k) => {
    const prevStatus = decisions[k]?.status
    if (prevStatus === 'applied' || prevStatus === 'edited') {
      const refIdForRevert = String(ref.id ?? ref.index ?? i)
      useCheckStore.getState().revertCorrectionInStore?.(refIdForRevert)
      useHistoryStore.getState().optimisticRevertCorrection?.(refIdForRevert)
    }
    setDecision(k, { status: 'rejected' })
  }

  const applyAllVisible = async () => {
    // Compute the target set SYNCHRONOUSLY from the current decisions —
    // do NOT derive it as a side-effect inside the setDecisions updater,
    // because React defers that updater to the render phase, leaving
    // `targets` empty when the optimistic/re-verify block below runs. That
    // timing bug is why the badge moved on single-fix but never on
    // "apply all". Skip user-edited rows (their text is authoritative).
    const targets = []
    filtered.forEach(({ ref }, i) => {
      const k = keyFor(ref, i)
      if (decisions[k]?.status === 'edited') return
      targets.push({ ref, i, k })
    })
    // Snapshot every targeted ref BEFORE marking decisions, so Restore
    // can roll back any of them. The map is keyed by row key so
    // per-row restore stays independent even after a bulk apply.
    for (const { ref, k } of targets) snapshotIfMissing(k, ref)
    setDecisions(prev => {
      const next = { ...prev }
      for (const { k } of targets) next[k] = { status: 'applied' }
      return next
    })
    if (selectedCheckId && targets.length) {
      // Optimistic local flip so the badge climbs immediately for every
      // accepted correction; /verify confirms in the background. Update
      // BOTH stores — historical view reads selectedCheck.results,
      // current-check view reads useCheckStore.references.
      const histStore = useHistoryStore.getState()
      const checkStoreApi = useCheckStore.getState()
      for (const { ref, i } of targets) {
        const refIdStr = String(ref.id ?? ref.index ?? i)
        histStore.optimisticApplyCorrection?.(refIdStr)
        checkStoreApi.applyCorrectionInStore?.(refIdStr)
      }
      // Re-verify the applied refs in parallel (cap 4) so the badge updates.
      const queue = targets.slice()
      const worker = async () => {
        while (queue.length) {
          const { ref, i } = queue.shift()
          try { await verifyReferenceInCheck(selectedCheckId, String(ref.id ?? ref.index ?? i), { apply_correction: true }) } catch (_e) { /* best-effort */ }
        }
      }
      await Promise.all([worker(), worker(), worker(), worker()])
      // No force-reload: it would wipe the optimistic `_pre_correction`
      // snapshots and leave "Reset" unable to roll the badge back. The
      // optimistic updates already drove the badge to its applied state.
      try { window.dispatchEvent(new Event('refchecker:usage-changed')) } catch { /* no-op */ }
    }
  }
  const resetDecisions = () => {
    // Reset the undo list AND roll back every optimistic correction so the
    // HealthBadge returns to the pre-apply value. Revert BOTH stores so the
    // chip moves for the historical view too (it reads selectedCheck.results),
    // not just the current-check view (useCheckStore.references).
    useCheckStore.getState().revertAllCorrections?.()
    useHistoryStore.getState().revertAllOptimisticCorrections?.()
    setDecisions({})
  }

  const startEditing = (k, currentText) => {
    setEditingKey(k); setEditBuffer(currentText)
  }
  const saveEdit = (k) => {
    setDecision(k, { status: 'edited', text: editBuffer })
    setEditingKey(null); setEditBuffer('')
  }
  const cancelEdit = () => { setEditingKey(null); setEditBuffer('') }

  // Font matched to the citation style (serif for narrative styles,
  // monospace for BibTeX/\bibitem). Applied to both diff sides + the
  // edit textarea so the preview matches what'll land in the document.
  const styleFont = STYLE_FONT[format] || 'inherit'
  const isMonoStyle = format === 'bibtex' || format === 'bibitem'

  const acceptedRefs = useMemo(() => {
    // Order respects the displayed (filtered + sorted) order so the
    // exported list matches what the user sees.
    return filtered
      .map(({ ref }, i) => ({ ref, i, key: keyFor(ref, i) }))
      .filter(({ key }) => decisions[key]?.status === 'applied' || decisions[key]?.status === 'edited')
  }, [filtered, decisions])

  const acceptedText = useMemo(() => {
    return acceptedRefs
      .map(({ ref, i, key }) => decisions[key]?.text || exportReferenceAsStyle(ref, format, i))
      .join('\n\n')
  }, [acceptedRefs, decisions, format])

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

  if (categorized.length === 0) {
    return (
      <div className="rc-card">
        {isCheckComplete ? (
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
      {notice && <Notice tone={notice.tone} onDismiss={clearNotice}>{notice.text}</Notice>}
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
            <select
              value={format}
              onChange={(e) => setFormat(e.target.value, { userSelected: true })}
              className="rc-select rc-select-sm"
              aria-label="Citation style"
              title="Citation style"
            >
              {CITATION_STYLES.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
              {customStyles.length > 0 && <optgroup label="Custom">
                {customStyles.map(s => <option key={s.id} value={`custom:${s.id}`}>{s.label || s.id}</option>)}
              </optgroup>}
            </select>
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
          <button onClick={applyAllVisible} disabled={filtered.length === 0}
            className="rc-btn rc-control rc-btn-primary"
            type="button"
          >Apply all visible</button>
          <button onClick={resetDecisions} disabled={appliedCount + rejectedCount === 0}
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

      {suggestFor && (
        <div className="p-3 rc-card space-y-2">
          <div className="flex items-center justify-between flex-wrap gap-2">
            <div className="text-xs font-medium" style={{ color: 'var(--color-text-primary)' }}>
              Real-paper candidates for the flagged reference
              <span style={{ color: 'var(--color-text-secondary)' }}> (top {suggestFor.candidates.length} from Semantic Scholar)</span>
            </div>
            <button onClick={() => setSuggestFor(null)} className="rc-iconbtn rc-iconbtn-sm rc-control" type="button" aria-label="Close suggestions" title="Close suggestions"><Icon name="close" size={14} /></button>
          </div>
          {suggestFor.candidates.length === 0 ? (
            <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
              No matching paper was found. The cited title may be too generic, or the work may not be in Semantic Scholar.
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
                      {c.year ? ` · ${c.year}` : ''}{c.doi ? ` · ${c.doi}` : ''}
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
            <button onClick={handleAddRef} disabled={busyKey === '__add__'}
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
          const decision = decisions[key]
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
            <div key={key}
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
                    [{ref.index ?? '?'}] {ref.title || 'No title extracted'}
                  </span>
                  <div className="flex items-center gap-2 flex-shrink-0">
                    {tagBadges.map(id => (
                      <span key={id} className="inline-flex items-center gap-1 text-xs" style={{ color: VERDICTS[id].color }}>
                        <StatusMark status={id} size={14} decorative /> {VERDICTS[id].label}
                      </span>
                    ))}
                    {decision && (
                      <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>· {decision.status}</span>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-1 flex-wrap">
                  <button onClick={() => applyAndReverify(ref, i)}
                    className="rc-btn rc-btn-sm rc-btn-outline rc-control rc-toggle" aria-pressed={decision?.status === 'applied'}
                    type="button"
                  >Apply fix</button>
                  <button onClick={() => rejectCorrection(ref, i, key)}
                    className="rc-btn rc-btn-sm rc-btn-outline rc-control rc-toggle" aria-pressed={decision?.status === 'rejected'}
                    type="button"
                  >Don't apply</button>
                  <button onClick={() => startEditing(key, correctedStr)}
                    className="rc-btn rc-btn-sm rc-btn-outline rc-control rc-toggle" aria-pressed={editingKey === key}
                    type="button"
                  >Edit</button>
                  <button onClick={() => copy(key, correctedStr)}
                    className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                    type="button"
                  >{copiedKey === key ? 'Copied' : 'Copy'}</button>
                  {(decision?.status === 'applied' || decision?.status === 'edited') && (
                    <button onClick={() => restoreOriginal(ref, i)}
                      className="rc-btn rc-btn-sm rc-btn-outline rc-control"
                      type="button"
                      title={originalSnapshots[key]
                        ? 'Roll this fix back to the original cited values and re-verify.'
                        : 'No snapshot available for this row — pressing Restore just clears the local decision; the stored ref keeps the fix.'}
                    ><Icon name="undo" size={12} /> Restore</button>
                  )}
                  {tags.has('hallucination') && (() => {
                    const ident = String(ref.id ?? ref.index ?? i)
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
                    const ident = String(ref.id ?? ref.index ?? i)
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
                    <ul className="mt-2 text-xs list-disc list-inside" style={{ color: 'var(--color-error)' }}>
                      {(ref.errors || []).slice(0, 4).map((e, j) => (
                        <li key={j}>{formatIssueLine(e)}</li>
                      ))}
                    </ul>
                  )}
                </div>
                <div className="p-3" style={{ borderLeft: '1px solid var(--color-border)', minWidth: 0 }}>
                  <div className="text-xs mb-1 flex items-center gap-1" style={{ color: 'var(--color-text-secondary)' }}>
                    Suggested correction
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
                        <button onClick={() => saveEdit(key)}
                          className="rc-btn rc-control rc-btn-primary"
                          type="button"
                        >Save edit</button>
                        <button onClick={cancelEdit}
                          className="rc-btn rc-control rc-btn-outline"
                          type="button"
                        >Cancel</button>
                      </div>
                    </div>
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
