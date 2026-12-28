import { useMemo } from 'react'
import ReferenceCard from '../ReferenceCard/ReferenceCard'
import { useCheckStore } from '../../stores/useCheckStore'
import { applyStatusFilter } from '../../utils/referenceStatus'
import RemovedRefsStrip from './RemovedRefsStrip'
import { getVerdict } from '../../utils/verdicts'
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
import NoReferences from './NoReferences'

/**
 * List of references being checked.
 *
 * @param {boolean} isCheckComplete the run has ended, whether it finished, failed or was cancelled
 * @param {string} runStatus 'completed' | 'cancelled' | 'error' | 'in_progress'
 */
export default function ReferenceList({ references, isLoading, isCheckComplete = false, runStatus = isCheckComplete ? 'completed' : 'in_progress', aiOnly = false }) {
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
        <NoReferences runStatus={runStatus} aiOnly={aiOnly} onOpenSettings={() => openSettings('General')} />
      </div>
    )
  }

  return (
    <div className="rc-card relative">
      {notice && !notice.refId && <Notice tone={notice.tone} className="rc-notice-pinned m-3" onDismiss={clearNotice}>{notice.text}</Notice>}
      <div className="flex items-center gap-3 px-4 border-b" style={{ minHeight: 48 }}>
        <h3 className="rc-section-title">
          References ({sortedReferences.length})
        </h3>
        {statusFilter.length > 0 && (
          <span className="rc-hint">
            Showing {filteredReferences.length} ({statusFilter.map(f => getVerdict(f).label.toLowerCase()).join(', ')})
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
        busy={!!busyKey}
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
            // By identity: what is open or typed in a card stays with its reference
            // when the list is filtered or one is removed.
            <div key={ident} data-reference-row>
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
