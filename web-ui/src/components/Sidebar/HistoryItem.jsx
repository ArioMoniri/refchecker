import { useState, useMemo, memo } from 'react'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useCheckStore } from '../../stores/useCheckStore'
import { useStyleStore } from '../../stores/useStyleStore'
import { formatDate, filterIssuesForStyle, plural, countLabel } from '../../utils/formatters'
import { logger } from '../../utils/logger'
import { buildReferenceSummary } from '../../utils/referenceStatus'
import * as api from '../../utils/api'
import Icon, { Spinner } from '../common/Icon'
import StatusMark from '../common/StatusMark'

/**
 * Convert arXiv ID to full URL if needed
 */
function expandArxivId(source) {
  if (!source) return source
  // If it's already a URL, return as-is
  if (source.startsWith('http://') || source.startsWith('https://')) {
    return source
  }
  // If it's an arXiv ID (handles both "2310.02238" and "arXiv:2310.02238" formats)
  const arxivMatch = source.match(/^(?:arXiv:)?(\d{4}\.\d{4,5}(?:v\d+)?)$/i)
  if (arxivMatch) {
    return `https://arxiv.org/abs/${arxivMatch[1]}`
  }
  // Otherwise return as-is
  return source
}

/**
 * Individual history item in the sidebar
 * @param {Object} props
 * @param {Object} props.item - The history item data
 * @param {boolean} props.isSelected - Whether this item is currently selected
 * @param {boolean} [props.compact=false] - Whether to show in compact mode (for batch groups)
 */
const HistoryItem = memo(function HistoryItem({ item, isSelected, compact = false }) {
  const { selectCheck, updateLabel, deleteCheck, updateHistoryProgress } = useHistoryStore()
  // Only subscribe to the specific values we need to minimize re-renders
  const currentSessionId = useCheckStore(state => state.sessionId)
  const storeCancelCheck = useCheckStore(state => state.cancelCheck)
  const [isEditing, setIsEditing] = useState(false)
  const [editValue, setEditValue] = useState('')
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false)
  const [isCancelling, setIsCancelling] = useState(false)

  const displayLabel = item.custom_label || item.paper_title || 'Untitled Check'

  const isPlaceholder = item.id === -1
  const isInProgress = item.status === 'in_progress'
  const isComplete = ['completed', 'cancelled', 'error'].includes(item.status)

  const isCurrentCheck = useCheckStore(state => state.currentCheckId === item.id)
  const liveReferences = useCheckStore(state => (isCurrentCheck ? state.references : null))
  const liveStats = useCheckStore(state => (isCurrentCheck ? state.stats : null))
  const liveStatus = useCheckStore(state => (isCurrentCheck ? state.status : null))
  // Subscribe to the active citation style so the per-history-item
  // counters re-evaluate when the user flips the style dropdown — the
  // sidebar otherwise lagged behind the main view's style-aware counts.
  const activeStyle = useStyleStore(s => s.format)
  const summaryCounts = useMemo(() => {
    const rawRefs = Array.isArray(liveReferences) && liveReferences.length > 0
      ? liveReferences
      : (Array.isArray(item.results) ? item.results : [])
    // Apply the same style filter the main Summary chips and Corrections
    // tab use, so the sidebar badge never reads "⚠1" while the main
    // view shows 0 warnings (which happens when the only warning is a
    // style-suppressed AJNR-type venue mismatch under Vancouver).
    const refs = (rawRefs || []).map(r => {
      if (!r) return r
      const filteredErrors = filterIssuesForStyle(r.errors, r, activeStyle)
      const filteredWarnings = filterIssuesForStyle(r.warnings, r, activeStyle)
      if (filteredErrors === r.errors && filteredWarnings === r.warnings) return r
      return { ...r, errors: filteredErrors, warnings: filteredWarnings }
    })
    const stats = isCurrentCheck && liveStats ? liveStats : item
    const summaryIsComplete = isCurrentCheck
      ? ['completed', 'cancelled', 'error'].includes(liveStatus)
      : isComplete
    return buildReferenceSummary({ stats, references: refs, isComplete: summaryIsComplete })
  }, [isCurrentCheck, liveStats, liveStatus, liveReferences, item, isComplete, activeStyle])

  const totalRefs = summaryCounts.totalRefs
  const processedRefs = summaryCounts.processedRefs
  const progressPercent = summaryCounts.progressPercent
  const refsWithErrors = summaryCounts.references.errors
  const refsWithWarningsOnly = summaryCounts.references.warnings
  const refsWithSuggestionsOnly = summaryCounts.references.suggestions
  const unverifiedCount = summaryCounts.references.unverified
  const hallucinationCount = summaryCounts.references.hallucinated

  const handleClick = () => {
    if (!isEditing && !isSelected) {
      logger.info('HistoryItem', `Selecting check ${item.id}`)
      selectCheck(item.id)
    }
  }

  const handleEditStart = (e) => {
    e.stopPropagation()
    setEditValue(displayLabel)
    setIsEditing(true)
  }

  const handleEditSave = async () => {
    if (editValue.trim() && editValue.trim() !== displayLabel) {
      try {
        await updateLabel(item.id, editValue.trim())
        logger.info('HistoryItem', `Label updated for ${item.id}`)
      } catch (error) {
        logger.error('HistoryItem', 'Failed to update label', error)
      }
    }
    setIsEditing(false)
  }

  const handleEditCancel = () => {
    setIsEditing(false)
  }

  const handleKeyDown = (e) => {
    if (e.key === 'Enter') {
      handleEditSave()
    } else if (e.key === 'Escape') {
      handleEditCancel()
    }
  }

  const handleDelete = async (e) => {
    e.stopPropagation()
    setIsConfirmingDelete(true)
  }

  const handleConfirmDelete = async (e) => {
    e.stopPropagation()
    try {
      await deleteCheck(item.id)
      logger.info('HistoryItem', `Deleted check ${item.id}`)
    } catch (error) {
      logger.error('HistoryItem', 'Failed to delete', error)
    }
    setIsConfirmingDelete(false)
  }

  const handleCancelDelete = (e) => {
    e.stopPropagation()
    setIsConfirmingDelete(false)
  }

  const handleCancelCheck = async (e) => {
    e.stopPropagation()
    if (!item.session_id || isCancelling) return
    
    setIsCancelling(true)
    try {
      logger.info('HistoryItem', `Cancelling check ${item.session_id}`)
      await api.cancelCheck(item.session_id)
      
      // Update history item status
      updateHistoryProgress(item.id, { status: 'cancelled' })
      
      // If this is the current session, also update check store
      if (item.session_id === currentSessionId) {
        storeCancelCheck()
      }
      
      logger.info('HistoryItem', `Check ${item.id} cancelled`)
    } catch (error) {
      logger.error('HistoryItem', 'Failed to cancel check', error)
      // Still mark as cancelled since the check may have already finished
      updateHistoryProgress(item.id, { status: 'cancelled' })
      if (item.session_id === currentSessionId) {
        storeCancelCheck()
      }
    } finally {
      setIsCancelling(false)
    }
  }

  // One entry per verdict that occurs. The mark is decorative; the title names
  // the verdict and its count.
  const showCounts = !isPlaceholder && (processedRefs > 0 || isComplete)
  const counts = [
    ['error', refsWithErrors, `${countLabel(refsWithErrors, 'ref')} with ${plural(refsWithErrors, 'an error', 'errors')}`],
    ['warning', refsWithWarningsOnly, `${countLabel(refsWithWarningsOnly, 'ref')} with ${plural(refsWithWarningsOnly, 'a warning', 'warnings')}`],
    ['suggestion', refsWithSuggestionsOnly, `${countLabel(refsWithSuggestionsOnly, 'ref')} with ${plural(refsWithSuggestionsOnly, 'a suggestion', 'suggestions')}`],
    ['unverified', unverifiedCount, countLabel(unverifiedCount, 'unverified ref')],
    ['hallucination', hallucinationCount, countLabel(hallucinationCount, 'likely hallucinated ref')],
  ].filter(([, n]) => n > 0)
  const allVerified = item.status === 'completed' && counts.length === 0 && totalRefs > 0
    && summaryCounts.references.verified >= totalRefs
  const beforeEnd = (item.status === 'error' || item.status === 'cancelled') && counts.length > 0

  const statusText = isPlaceholder ? 'Start a new check'
    : item.status === 'error' ? 'Check failed'
      : item.status === 'cancelled' ? 'Cancelled'
        : isInProgress ? (totalRefs > 0 ? `${processedRefs}/${totalRefs}` : 'Extracting...')
          // Finished without a result for some: stopped by a restart, or added since.
          : processedRefs < totalRefs ? `${processedRefs} of ${countLabel(totalRefs, 'ref')} checked`
            : countLabel(totalRefs, 'ref')

  return (
    <div
      data-history-item
      onClick={handleClick}
      className={`rc-history-item cursor-pointer ${!isSelected ? 'history-item-hoverable' : ''} ${compact ? 'rc-history-item-compact' : ''}`}
      data-selected={isSelected || undefined}
    >
      {isEditing ? (
        <input
          type="text"
          value={editValue}
          onChange={(e) => setEditValue(e.target.value)}
          onBlur={handleEditSave}
          onKeyDown={handleKeyDown}
          onClick={(e) => e.stopPropagation()}
          autoFocus
          aria-label="Check label"
          className="rc-input"
          style={{ height: 28 }}
        />
      ) : isPlaceholder ? (
        // The "New refcheck" button above does the same for the keyboard.
        <div className="rc-history-title">{displayLabel}</div>
      ) : (
        // A real button, so a check can be opened from the keyboard. The row
        // keeps its own click handler for the space around it.
        <button
          type="button"
          className="rc-history-title no-hover-fx"
          aria-current={isSelected ? 'true' : undefined}
          onClick={(e) => { e.stopPropagation(); handleClick() }}
          title={displayLabel}
        >
          {displayLabel}
        </button>
      )}

      {/* Source URL, not for pasted text or uploads, which use temp paths */}
      {!isPlaceholder && item.paper_source && item.source_type !== 'text' && item.source_type !== 'file' && (
        <div className="rc-history-meta truncate" title={expandArxivId(item.paper_source)}>
          {expandArxivId(item.paper_source)}
        </div>
      )}
      {!compact && item.timestamp && !isPlaceholder && (
        <div className="rc-history-meta">{formatDate(item.timestamp)}</div>
      )}

      <div className="rc-history-meta flex items-center gap-2">
        <div className="flex items-center gap-x-2 flex-1 min-w-0 flex-wrap tabular-nums">
          {isInProgress && <Spinner size={12} />}
          <span
            className="truncate"
            style={{ color: item.status === 'error' ? 'var(--color-error)' : item.status === 'cancelled' ? 'var(--color-warning)' : undefined }}
          >
            {statusText}
          </span>
          {showCounts && counts.map(([id, n, title]) => (
            <span
              key={id}
              className="inline-flex items-center gap-1"
              title={title}
              role="img"
              aria-label={beforeEnd ? `${title} before it ${item.status === 'error' ? 'failed' : 'was cancelled'}` : title}
            >
              <StatusMark status={id} size={12} decorative />
              <span>{n}</span>
            </span>
          ))}
          {/* Only when every reference is verified, not merely free of issues */}
          {allVerified && <StatusMark status="verified" size={12} label="All references verified" />}
        </div>
        {isInProgress && item.session_id && (
          <button
            type="button"
            onClick={handleCancelCheck}
            disabled={isCancelling}
            className="history-item-cancel rc-btn rc-btn-sm rc-btn-danger rc-control"
            title="Cancel this check"
          >
            {isCancelling ? 'Cancelling' : 'Cancel'}
          </button>
        )}
      </div>

      {isInProgress && totalRefs > 0 && (
        <div className="mt-1">
          <div className="rc-progress" style={{ height: 3 }} aria-hidden="true">
            <span style={{ transform: `scaleX(${Math.round(progressPercent) / 100})` }} />
          </div>
          <p className="rc-history-meta mt-0.5">{Math.round(progressPercent)}% complete</p>
        </div>
      )}

      {/* Laid over the end of the title; also shown on keyboard focus. */}
      {isConfirmingDelete ? (
        <div
          key="confirm"
          className="rc-history-actions"
          style={{ opacity: 1 }}
          onKeyDown={(e) => {
            if (e.key !== 'Escape') return
            e.stopPropagation()
            setIsConfirmingDelete(false)
          }}
          onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setIsConfirmingDelete(false) }}
        >
          <button type="button" onClick={handleConfirmDelete} className="rc-btn rc-btn-sm rc-btn-danger rc-control" title="Confirm delete">
            Delete
          </button>
          <button type="button" autoFocus onClick={handleCancelDelete} className="rc-btn rc-btn-sm rc-btn-ghost rc-control" title="Keep this check">
            Keep
          </button>
        </div>
      ) : !isEditing && !isPlaceholder && (
        <div className="history-item-actions rc-history-actions">
          <button type="button" onClick={handleEditStart} className="rc-iconbtn rc-iconbtn-sm rc-control" title="Edit label" aria-label={`Edit label of ${displayLabel}`}>
            <Icon name="edit" size={14} />
          </button>
          <button type="button" onClick={handleDelete} className="rc-iconbtn rc-iconbtn-sm rc-control" title="Delete" aria-label={`Delete ${displayLabel}`}>
            <Icon name="trash" size={14} />
          </button>
        </div>
      )}
    </div>
  )
})

export default HistoryItem
