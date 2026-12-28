import { useMemo } from 'react'
import ReferenceCard from '../ReferenceCard/ReferenceCard'
import { useCheckStore } from '../../stores/useCheckStore'
import { applyStatusFilter } from '../../utils/referenceStatus'
import { applyStyleToReference } from '../../utils/styleIssues'
import { refNumber, refRequestId } from '../../utils/referenceIdentity'
import useReferenceActions from '../../hooks/useReferenceActions'
import { useStyleStore } from '../../stores/useStyleStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import CardBoundary from '../common/CardBoundary'
import EmptyState from '../common/EmptyState'
import Icon, { Spinner } from '../common/Icon'
import Notice from '../common/Notice'
import {
  AddReferencePanel,
  SuggestAltPanel,
  ReferenceRowActions,
} from './ReferenceActionsBar'

// Why there is nothing to list. Only a completed run has shown that the
// document holds no references.
function NoReferences({ runStatus, onOpenSettings }) {
  if (runStatus === 'cancelled') {
    return (
      <EmptyState icon="alert" title="This check was stopped">
        No result was saved before it stopped, so this says nothing about the references in the document. Run the check again to see them.
      </EmptyState>
    )
  }
  if (runStatus === 'error') {
    return (
      <EmptyState icon="alert" title="This check failed">
        It ended before any reference was saved, so this says nothing about the references in the document. The reason is shown above when the server gave one.
      </EmptyState>
    )
  }
  if (runStatus === 'completed') {
    return (
      <EmptyState
        icon="alert"
        title="No references found in this document"
        action={(
          <button type="button" className="rc-btn rc-btn-form rc-btn-outline rc-control" onClick={onOpenSettings}>
            Open extraction settings
          </button>
        )}
      >
        The extractor finished but produced zero references. The file may have no bibliography, the wrong format, or the extraction mode may need to be changed (Settings, Reference Extraction).
      </EmptyState>
    )
  }
  return (
    <EmptyState icon="file" title="No references extracted yet">
      References will appear here as they are found.
    </EmptyState>
  )
}

/**
 * List of references being checked.
 *
 * @param {boolean} isCheckComplete the run has ended, whether it finished, failed or was cancelled
 * @param {string} runStatus 'completed' | 'cancelled' | 'error' | 'in_progress'
 */
export default function ReferenceList({ references, isLoading, isCheckComplete = false, runStatus = isCheckComplete ? 'completed' : 'in_progress' }) {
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
    const sorted = (references || []).slice().sort((a, b) => {
      const aIndex = typeof a?.index === 'number' ? a.index : Number.MAX_SAFE_INTEGER
      const bIndex = typeof b?.index === 'number' ? b.index : Number.MAX_SAFE_INTEGER
      return aIndex - bIndex
    })
    // The citation style is applied before the status is read, as in the
    // Summary and on the Corrections tab, so a row never contradicts them.
    // The status itself stays as the server sent it: the card derives what to show.
    const styled = sorted.map(ref => applyStyleToReference(ref, activeStyle))
    return {
      sortedReferences: sorted,
      filteredReferences: applyStatusFilter(styled, statusFilter, isCheckComplete),
    }
  }, [references, statusFilter, isCheckComplete, activeStyle])

  if (isLoading) {
    return (
      <div className="rc-card">
        <EmptyState title={<span role="status" className="inline-flex items-center gap-2"><Spinner /> Loading references...</span>} />
      </div>
    )
  }

  if (!references || references.length === 0) {
    return (
      <div className="rc-card">
        <NoReferences runStatus={runStatus} onOpenSettings={() => openSettings('General')} />
      </div>
    )
  }

  return (
    <div className="rc-card relative">
      {notice && !notice.refId && <Notice tone={notice.tone} className="m-3" onDismiss={clearNotice}>{notice.text}</Notice>}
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
          const ident = refRequestId(ref, displayIndex)
          return (
            <div key={`ref-${ref.index ?? displayIndex}-${displayIndex}`} data-reference-row>
              <CardBoundary number={refNumber(ref, displayIndex)} title={ref.title} resetOn={ref}>
                <ReferenceCard
                  reference={ref}
                  index={ref.index ?? displayIndex}
                  displayIndex={displayIndex}
                  totalRefs={sortedReferences.length}
                  isCheckComplete={isCheckComplete}
                />
              </CardBoundary>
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
              {notice?.refId === ident && (
                <Notice tone={notice.tone} className="mx-4 mb-3" onDismiss={clearNotice}>{notice.text}</Notice>
              )}
              {suggestFor?.ref_id === ident && (
                <SuggestAltPanel suggestFor={suggestFor} number={refNumber(ref, displayIndex)} onClose={() => setSuggestFor(null)} />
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
