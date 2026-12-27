import { useMemo, useState } from 'react'
import HistoryItem from './HistoryItem'
import * as api from '../../utils/api'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { formatDate } from '../../utils/formatters'
import { logger } from '../../utils/logger'
import Icon, { Spinner } from '../common/Icon'

/**
 * Collapsible group of batch checks in the history sidebar
 */
export default function BatchGroup({
  batchId,
  batchLabel,
  items,
  isCollapsed,
  onToggle,
  selectedCheckId,
}) {
  const [isCancelling, setIsCancelling] = useState(false)
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false)
  const [isEditingLabel, setIsEditingLabel] = useState(false)
  const [editValue, setEditValue] = useState('')
  const { fetchHistory, deleteCheck, selectBatch } = useHistoryStore()

  const handleEditStart = (e) => {
    e.stopPropagation()
    setEditValue(batchLabel || `Batch of ${items.length} ${items.length === 1 ? 'paper' : 'papers'}`)
    setIsEditingLabel(true)
  }

  const handleEditSave = async () => {
    if (editValue.trim() && editValue.trim() !== batchLabel) {
      try {
        await api.updateBatchLabel(batchId, editValue.trim())
        await fetchHistory()
        logger.info('BatchGroup', `Label updated for batch ${batchId}`)
      } catch (error) {
        logger.error('BatchGroup', 'Failed to update label', error)
      }
    }
    setIsEditingLabel(false)
  }

  const handleEditKeyDown = (e) => {
    if (e.key === 'Enter') {
      handleEditSave()
    } else if (e.key === 'Escape') {
      setIsEditingLabel(false)
    }
  }

  // Calculate batch stats
  const stats = useMemo(() => {
    const total = items.length
    const completed = items.filter(i => i.status === 'completed').length
    const inProgress = items.filter(i => i.status === 'in_progress').length
    const errors = items.filter(i => i.status === 'error').length
    
    // Get most recent timestamp from items
    const timestamps = items
      .map(i => i.timestamp)
      .filter(Boolean)
      .sort((a, b) => new Date(b) - new Date(a))
    const mostRecentTimestamp = timestamps[0] || null
    
    return {
      total,
      completed,
      inProgress,
      errors,
      isComplete: completed + errors === total && inProgress === 0,
      mostRecentTimestamp,
    }
  }, [items])

  // Check if any item in batch is selected
  const hasSelectedItem = items.some(i => i.id === selectedCheckId)

  const handleCancelBatch = async (e) => {
    e.stopPropagation()
    if (isCancelling) return
    
    setIsCancelling(true)
    try {
      logger.info('BatchGroup', `Cancelling batch ${batchId}`)
      await api.cancelBatch(batchId)
      await fetchHistory()
      logger.info('BatchGroup', `Batch ${batchId} cancelled`)
    } catch (error) {
      logger.error('BatchGroup', 'Failed to cancel batch', error)
    } finally {
      setIsCancelling(false)
    }
  }

  const handleDeleteClick = (e) => {
    e.stopPropagation()
    setIsConfirmingDelete(true)
  }

  const handleConfirmDelete = async (e) => {
    e.stopPropagation()
    // v0.7.47: Delete now cancels any in-progress children FIRST, then
    // deletes the lot. User asked: "delete button should cancel and the
    // delete all". This single confirmation does both — no more
    // dangling running tasks after the user thought they killed the
    // batch.
    try {
      const inProgress = items.filter(i => i.status === 'in_progress').length
      if (inProgress > 0) {
        logger.info('BatchGroup', `Pre-cancelling ${inProgress} in-progress before delete`)
        try { await api.cancelBatch(batchId) } catch (e) { logger.warning?.('BatchGroup', 'cancelBatch pre-delete failed', e) }
        // Tiny grace period so the backend's cancel propagation lands
        // before the delete fires. Without this we sometimes raced and
        // deleted rows whose async tasks were still mid-write,
        // producing FK constraint warnings in the server log.
        await new Promise(r => setTimeout(r, 300))
      }
      // Delete all items in the batch
      for (const item of items) {
        await deleteCheck(item.id)
      }
      logger.info('BatchGroup', `Batch ${batchId} cancelled and all children deleted`)
    } catch (error) {
      logger.error('BatchGroup', 'Failed to cancel+delete batch', error)
    }
    setIsConfirmingDelete(false)
  }

  const handleCancelDelete = (e) => {
    e.stopPropagation()
    setIsConfirmingDelete(false)
  }

  const handleHeaderClick = () => {
    // v0.7.45: open the batch summary view instead of jumping to the
    // first child. The aggregate counts, budget chip, and per-paper
    // status list live there; users can Open into a specific child
    // from the summary if they want.
    selectBatch(batchId)
  }

  const handleToggleClick = (e) => {
    e.stopPropagation()
    onToggle()
  }

  const label = batchLabel || `Batch of ${stats.total} ${stats.total === 1 ? 'paper' : 'papers'}`

  return (
    <div>
      <div
        onClick={handleHeaderClick}
        className="rc-history-item history-item-hoverable cursor-pointer"
        data-selected={hasSelectedItem || undefined}
        style={{ paddingLeft: 32 }}
      >
        <button
          type="button"
          onClick={handleToggleClick}
          className="rc-iconbtn rc-iconbtn-sm rc-control absolute"
          style={{ left: 6, top: 7 }}
          title={isCollapsed ? 'Expand' : 'Collapse'}
          aria-label={`${isCollapsed ? 'Expand' : 'Collapse'} ${label}`}
          aria-expanded={!isCollapsed}
        >
          <Icon name={isCollapsed ? 'chevron-right' : 'chevron-down'} size={14} />
        </button>

        {isEditingLabel ? (
          <input
            type="text"
            value={editValue}
            onChange={(e) => setEditValue(e.target.value)}
            onBlur={handleEditSave}
            onKeyDown={handleEditKeyDown}
            onClick={(e) => e.stopPropagation()}
            autoFocus
            aria-label="Batch label"
            className="rc-input"
            style={{ height: 28 }}
          />
        ) : (
          <button
            type="button"
            className="rc-history-title no-hover-fx"
            onClick={(e) => { e.stopPropagation(); handleHeaderClick() }}
            title={label}
          >
            {label}
          </button>
        )}

        {stats.mostRecentTimestamp && (
          <div className="rc-history-meta">{formatDate(stats.mostRecentTimestamp)}</div>
        )}

        <div className="rc-history-meta flex items-center gap-2">
          <span className="flex-1 inline-flex items-center gap-1.5 tabular-nums">
            {stats.inProgress > 0 && <Spinner size={12} />}
            {stats.completed}/{stats.total} done
            {stats.errors > 0 && <span style={{ color: 'var(--color-error)' }}>{stats.errors} failed</span>}
          </span>
          {stats.inProgress > 0 && (
            <button
              type="button"
              onClick={handleCancelBatch}
              disabled={isCancelling}
              className="history-item-cancel rc-btn rc-btn-sm rc-btn-danger rc-control"
              title="Cancel all in batch"
            >
              {isCancelling ? 'Cancelling' : 'Cancel'}
            </button>
          )}
        </div>

        {isConfirmingDelete ? (
          <div className="rc-history-actions" style={{ opacity: 1 }}>
            <button type="button" onClick={handleConfirmDelete} className="rc-btn rc-btn-sm rc-btn-danger rc-control" title="Confirm delete">
              Delete
            </button>
            <button type="button" onClick={handleCancelDelete} className="rc-btn rc-btn-sm rc-btn-ghost rc-control" title="Keep this batch">
              Keep
            </button>
          </div>
        ) : !isEditingLabel && (
          <div className="history-item-actions rc-history-actions">
            <button type="button" onClick={handleEditStart} className="rc-iconbtn rc-iconbtn-sm rc-control" title="Edit batch label" aria-label={`Edit label of ${label}`}>
              <Icon name="edit" size={14} />
            </button>
            <button type="button" onClick={handleDeleteClick} className="rc-iconbtn rc-iconbtn-sm rc-control" title="Delete batch" aria-label={`Delete ${label}`}>
              <Icon name="trash" size={14} />
            </button>
          </div>
        )}
      </div>

      {!isCollapsed && (
        <div style={{ paddingLeft: 12 }}>
          {items.map(item => (
            <HistoryItem
              key={item.id}
              item={item}
              isSelected={item.id === selectedCheckId}
              compact
            />
          ))}
        </div>
      )}
    </div>
  )
}
