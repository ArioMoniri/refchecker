import { useMemo } from 'react'
import ReferenceCard from '../ReferenceCard/ReferenceCard'
import { useCheckStore } from '../../stores/useCheckStore'
import { getEffectiveReferenceStatus, llmFoundMetadataMatchesCitation } from '../../utils/referenceStatus'
import useReferenceActions from '../../hooks/useReferenceActions'
import { useStyleStore } from '../../stores/useStyleStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { filterIssuesForStyle } from '../../utils/formatters'
import EmptyState from '../common/EmptyState'
import Icon, { Spinner } from '../common/Icon'
import Notice from '../common/Notice'
import {
  AddReferencePanel,
  SuggestAltPanel,
  ReferenceRowActions,
} from './ReferenceActionsBar'

/**
 * Derive status from reference data, trusting backend final statuses
 * @param {Object} ref - Reference object
 * @param {boolean} isCheckComplete - Whether the overall check has completed/cancelled
 */
const computeDerivedStatus = (ref, isCheckComplete = false) => {
  return getEffectiveReferenceStatus(ref, isCheckComplete)
}

/**
 * List of references being checked
 */
export default function ReferenceList({ references, isLoading, isCheckComplete = false }) {
  const statusFilter = useCheckStore(s => s.statusFilter)
  const clearStatusFilter = useCheckStore(s => s.clearStatusFilter)
  const openSettings = useSettingsStore(s => s.openSettings)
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
    handleReverify,
    removedRefs,
    handleRestoreRef,
    clearRemovedRefs,
    isReverifying,
    isSuggesting,
    isRemoving,
    notice,
    clearNotice,
  } = useReferenceActions()

  const activeStyle = useStyleStore(s => s.format)

  // Memoize all derived data to ensure consistency within a render
  const { sortedReferences, filteredReferences } = useMemo(() => {
    const filters = statusFilter.map(f => f.toLowerCase())

    const sorted = (references || []).slice().sort((a, b) => {
      const aIndex = typeof a?.index === 'number' ? a.index : Number.MAX_SAFE_INTEGER
      const bIndex = typeof b?.index === 'number' ? b.index : Number.MAX_SAFE_INTEGER
      return aIndex - bIndex
    })

    // Apply style-aware issue filtering BEFORE deriving status. Without
    // this, a ref whose only issue is a style-suppressed venue mismatch
    // (e.g. "AJNR Am J Neuroradiol" under Vancouver) renders with a red
    // error indicator on the row even though the Summary chips, health
    // badge, and Corrections tab — all of which DO style-filter —
    // report 0 errors / 0 corrections / 100% health. Aligning the row's
    // status with the rest of the UI removes that contradiction.
    const styleFiltered = sorted.map(ref => {
      const filteredErrors = filterIssuesForStyle(ref.errors, ref, activeStyle)
      const filteredWarnings = filterIssuesForStyle(ref.warnings, ref, activeStyle)
      if (filteredErrors === ref.errors && filteredWarnings === ref.warnings) {
        return ref
      }
      return { ...ref, errors: filteredErrors, warnings: filteredWarnings }
    })

    const normalized = styleFiltered.map(ref => ({
      ...ref,
      status: computeDerivedStatus(ref, isCheckComplete),
      errors: Array.isArray(ref.errors) ? ref.errors : [],
      warnings: Array.isArray(ref.warnings) ? ref.warnings : [],
    }))

    const filtered = normalized.filter(ref => {
      const status = (ref.status || '').toLowerCase()
      // If no filter, show all references including pending/checking/unchecked
      if (filters.length === 0) {
        return true
      }
      
      // Inclusive filtering: show refs that HAVE the selected issue type
      // (even if they also have other issues)
      return filters.some(filter => {
        switch (filter) {
          case 'verified':
            // Verified includes both pure verified AND those with only suggestions
            // (suggestions are for verified papers that could be improved)
            return status === 'verified' || status === 'suggestion'
          case 'error':
            // Has any error (non-unverified), but exclude refs already
            // classified as hallucinated — those errors are evidence of
            // the hallucination, displayed under the hallucinated card.
            if (status === 'hallucination') return false
            if (llmFoundMetadataMatchesCitation(ref)) return false
            return ref.errors?.some(e => e.error_type !== 'unverified')
          case 'warning':
            // Has any warning, excluding hallucinated refs.
            if (status === 'hallucination') return false
            if (llmFoundMetadataMatchesCitation(ref)) return false
            return ref.warnings?.length > 0
          case 'suggestion':
            // Has any suggestion
            return ref.suggestions?.length > 0
          case 'unverified':
            // Don't match refs currently showing as 'checking' (awaiting LLM check)
            if (status === 'checking') return false
            if (status === 'unverified' || status === 'hallucination') return true
            if (ref.errors?.some(e => e.error_type === 'unverified')) return true
            // Also include refs flagged LIKELY by the hallucination LLM, even when
            // error precedence would otherwise hide them, but skip cases where the
            // LLM-found metadata actually matches the citation.
            return ref.hallucination_assessment?.verdict === 'LIKELY' &&
              !llmFoundMetadataMatchesCitation(ref)
          case 'hallucination':
            if (status === 'hallucination') return true
            return ref.hallucination_assessment?.verdict === 'LIKELY' &&
              !llmFoundMetadataMatchesCitation(ref)
          default:
            // For other statuses (pending, checking, unchecked), match exactly
            return status === filter
        }
      })
    })

    return { sortedReferences: sorted, filteredReferences: filtered }
  }, [references, statusFilter, isCheckComplete, activeStyle])

  if (isLoading) {
    return (
      <div className="rc-card">
        <EmptyState title={<span role="status" className="inline-flex items-center gap-2"><Spinner /> Loading references...</span>} />
      </div>
    )
  }

  if (!references || references.length === 0) {
    // Differentiate "still extracting" from "extractor finished and found
    // nothing" — the latter case used to look identical to a working check
    // mid-extraction, which confused users into thinking the tool had hung.
    const finished = !!isCheckComplete
    return (
      <div className="rc-card">
        {finished ? (
          <EmptyState
            icon="alert"
            title="No references found in this document"
            action={(
              <button type="button" className="rc-btn rc-btn-form rc-btn-outline rc-control" onClick={() => openSettings('General')}>
                Open extraction settings
              </button>
            )}
          >
            The extractor finished but produced zero references. The file may have no bibliography, the wrong format, or the extraction mode may need to be changed (Settings, Reference Extraction).
          </EmptyState>
        ) : (
          <EmptyState icon="file" title="No references extracted yet">
            References will appear here as they are found.
          </EmptyState>
        )}
      </div>
    )
  }

  return (
    <div className="rc-card relative">
      {notice && <Notice tone={notice.tone} className="m-3" onDismiss={clearNotice}>{notice.text}</Notice>}
      <div className="flex items-center gap-3 px-4 border-b" style={{ minHeight: 48 }}>
        <h3 className="rc-section-title">
          References ({sortedReferences.length})
        </h3>
        {statusFilter.length > 0 && (
          <span className="rc-hint">
            Showing {filteredReferences.length} ({statusFilter.join(', ')})
          </span>
        )}
        {selectedCheckId && (
          <button
            type="button"
            onClick={() => setShowAdd(v => !v)}
            aria-expanded={showAdd}
            className="rc-btn rc-btn-outline rc-control ml-auto"
            title="Add a missing reference and verify it"
          >
            {showAdd ? 'Close form' : <><Icon name="plus" size={14} /> Add reference</>}
          </button>
        )}
      </div>

      {showAdd && (
        <AddReferencePanel
          newRef={newRef}
          setNewRef={setNewRef}
          busyKey={busyKey}
          onSave={handleAddRef}
          onCancel={() => setShowAdd(false)}
        />
      )}

      <SuggestAltPanel suggestFor={suggestFor} onClose={() => setSuggestFor(null)} />

      <RemovedRefsStrip
        removedRefs={removedRefs}
        busyKey={busyKey}
        onRestore={handleRestoreRef}
        onClear={clearRemovedRefs}
      />

      {filteredReferences.length === 0 ? (
        <EmptyState
          title="No references match this filter"
          action={<button type="button" className="rc-btn rc-btn-form rc-btn-outline rc-control" onClick={clearStatusFilter}>Show all references</button>}
        />
      ) : (
      <div className="divide-y rc-reference-list">
        {filteredReferences.map((ref, displayIndex) => {
          const ident = String(ref.id ?? ref.index ?? displayIndex)
          return (
            <div key={`ref-${ref.index ?? displayIndex}-${displayIndex}`} data-reference-row>
              <ReferenceCard
                reference={ref}
                index={ref.index ?? displayIndex}
                displayIndex={displayIndex}
                totalRefs={sortedReferences.length}
                isCheckComplete={isCheckComplete}
              />
              {selectedCheckId && (
                <ReferenceRowActions
                  reference={ref}
                  displayIndex={displayIndex}
                  selectedCheckId={selectedCheckId}
                  onSuggest={handleSuggestAlt}
                  onRemove={handleRemoveRef}
                  onReverify={handleReverify}
                  reverifyBusy={isReverifying(ident)}
                  suggestBusy={isSuggesting(ident)}
                  removeBusy={isRemoving(ident)}
                  globalBusy={!!globalBusy}
                />
              )}
            </div>
          )
        })}
      </div>
      )}
    </div>
  )
}

/**
 * Inline "Removed (N) — Undo" strip rendered above the references list.
 * Stash is scoped per-check (see useReferenceActions) so switching to
 * another history item starts fresh. Each entry has an Undo button that
 * calls addReferenceToCheck + verify, restoring the ref and moving the
 * health badge back.
 */
function RemovedRefsStrip({ removedRefs, busyKey, onRestore, onClear }) {
  if (!removedRefs || removedRefs.length === 0) return null
  // Block Undo only while another global action (Add / Restore) is in
  // flight. Per-row actions (Re-verify / Suggest / Remove) live in
  // their own sets and don't conflict with the global busy slot, so
  // Undo can run in parallel with them. Clear stays enabled — it's
  // purely local.
  const restoring = !!busyKey
  return (
    <div
      className="px-4 py-2 border-t text-xs flex items-center gap-2 flex-wrap"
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
              onClick={() => onRestore(snap)}
              disabled={restoring}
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
          onClick={onClear}
          className="rc-btn rc-btn-sm rc-btn-ghost rc-control"
          title="Discard the undo list"
        >
          Clear
        </button>
      </div>
    </div>
  )
}
