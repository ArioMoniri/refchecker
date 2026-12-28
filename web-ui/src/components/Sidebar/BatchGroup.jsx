import { useMemo, useState } from 'react'
import HistoryItem from './HistoryItem'
import * as api from '../../utils/api'
import { useViewStore } from '../../stores/useViewStore'
import { errorText } from '../../utils/errorText'
import RenameField from './RenameField'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { formatDate } from '../../utils/formatters'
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
  onOpen,
}) {
  const [isCancelling, setIsCancelling] = useState(false)
  const [isConfirmingDelete, setIsConfirmingDelete] = useState(false)
  const [isEditingLabel, setIsEditingLabel] = useState(false)
  const [problem, setProblem] = useState(null)
  const { fetchHistory, deleteBatch, updateBatchLabel, selectBatch, selectedBatchId } = useHistoryStore()
  const setView = useViewStore(s => s.setView)

  const handleEditStart = (e) => {
    e.stopPropagation()
    setIsEditingLabel(true)
  }

  const handleEditSave = async (name) => {
    setIsEditingLabel(false)
    setProblem(null)
    try {
      await updateBatchLabel(batchId, name)
    } catch (error) {
      setProblem(`The name was not saved. ${errorText(error)}`)
    }
  }

  // Calculate batch stats
  const stats = useMemo(() => {
    const total = items.length
    const completed = items.filter(i => i.status === 'completed').length
    const inProgress = items.filter(i => i.status === 'in_progress').length
    const errors = items.filter(i => i.status === 'error').length
    const cancelled = items.filter(i => i.status === 'cancelled').length
    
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
      cancelled,
      // History lists the newest checks; a large batch may reach further back.
      unlisted: Math.max(0, (items[0]?.batch_total || 0) - total),
      mostRecentTimestamp,
    }
  }, [items])

  // Check if any item in batch is selected
  const hasSelectedItem = items.some(i => i.id === selectedCheckId) || (selectedCheckId === null && selectedBatchId === batchId)

  const handleCancelBatch = async (e) => {
    e.stopPropagation()
    if (isCancelling) return
    
    setIsCancelling(true)
    setProblem(null)
    try {
      await api.cancelBatch(batchId)
      await fetchHistory()
    } catch (error) {
      setProblem(`This batch is still running. ${errorText(error)}`)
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
    setProblem(null)
    try {
      // One request for the whole batch: the server stops the papers still
      // running, and deletes those too old to be in this list.
      await deleteBatch(batchId)
    } catch (error) {
      setProblem(`This batch was not deleted. ${errorText(error)}`)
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
    setView('check')
    selectBatch(batchId)
    onOpen?.()
  }

  const handleToggleClick = (e) => {
    e.stopPropagation()
    onToggle()
  }

  const size = stats.total + stats.unlisted
  const label = batchLabel || `Batch of ${size} ${size === 1 ? 'paper' : 'papers'}`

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
          <RenameField value={label} label="Batch label" onSave={handleEditSave} onCancel={() => setIsEditingLabel(false)} />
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
            {stats.unlisted > 0 ? `Newest ${stats.total} of ${size} papers` : `${stats.completed}/${stats.total} done`}
            {stats.errors > 0 && <span style={{ color: 'var(--color-error)' }}>{stats.errors} failed</span>}
            {stats.cancelled > 0 && <span style={{ color: 'var(--color-warning)' }}>{stats.cancelled} cancelled</span>}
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

        {problem && <p role="alert" className="rc-history-meta" style={{ color: 'var(--color-error)' }}>{problem}</p>}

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
              onOpen={onOpen}
            />
          ))}
        </div>
      )}
    </div>
  )
}
