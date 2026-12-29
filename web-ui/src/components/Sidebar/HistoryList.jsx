import { useEffect, useState, useRef, useMemo } from 'react'
import { useHistoryStore } from '../../stores/useHistoryStore'
import HistoryItem from './HistoryItem'
import BatchGroup from './BatchGroup'
import { Spinner } from '../common/Icon'
import Notice from '../common/Notice'

/**
 * Scrollable list of historical checks, with batch grouping
 */
export default function HistoryList({ onOpen }) {
  const { history, selectedCheckId, isLoading, error, scrollTrigger, hasOlder, isLoadingOlder, showOlder } = useHistoryStore()
  const [showTimeoutMessage, setShowTimeoutMessage] = useState(false)
  const [collapsedBatches, setCollapsedBatches] = useState({})
  const scrollContainerRef = useRef(null)
  const fetchHistory = useHistoryStore(state => state.fetchHistory)

  // Periodically refresh history while any items are in-progress so that cards
  // whose WebSocket connections were lost (or never established) stay current.
  useEffect(() => {
    const hasInProgress = history.some(h => h.status === 'in_progress')
    if (!hasInProgress) return

    const interval = setInterval(() => {
      fetchHistory()
    }, 5000) // 5-second refresh while work is running

    return () => clearInterval(interval)
  }, [history, fetchHistory])

  // Group history items by batch_id
  const groupedHistory = useMemo(() => {
    const groups = []
    const batchMap = new Map()
    
    for (const item of history) {
      if (item.batch_id) {
        if (!batchMap.has(item.batch_id)) {
          const batchGroup = {
            type: 'batch',
            batch_id: item.batch_id,
            batch_label: item.batch_label,
            items: [],
            timestamp: item.timestamp,
          }
          batchMap.set(item.batch_id, batchGroup)
          groups.push(batchGroup)
        }
        batchMap.get(item.batch_id).items.push(item)
      } else {
        groups.push({ type: 'single', item })
      }
    }
    
    return groups
  }, [history])
  
  const toggleBatchCollapse = (batchId) => {
    setCollapsedBatches(prev => ({
      ...prev,
      [batchId]: !prev[batchId],
    }))
  }

  // Scroll to top when scrollTrigger changes (New Refcheck button clicked)
  useEffect(() => {
    if (scrollContainerRef.current) {
      scrollContainerRef.current.scrollTop = 0
    }
  }, [scrollTrigger])
  
  // Show a timeout message if loading takes too long
  useEffect(() => {
    if (isLoading && history.length === 0) {
      const timer = setTimeout(() => {
        setShowTimeoutMessage(true)
      }, 5000) // Show message after 5 seconds
      return () => clearTimeout(timer)
    } else {
      setShowTimeoutMessage(false)
    }
  }, [isLoading, history.length])

  if (isLoading && history.length === 0) {
    return (
      <div className="px-4 py-2 rc-hint" role="status">
        <span className="inline-flex items-center gap-2"><Spinner size={14} /> Loading...</span>
        {showTimeoutMessage && <p className="mt-2">Still loading. The server may be starting.</p>}
      </div>
    )
  }

  if (error && history.length === 0) {
    return (
      <div className="px-3">
        <Notice
          tone="error"
          title="Can't reach the RefChecker server"
          action={<button type="button" className="rc-btn rc-btn-outline rc-control" onClick={() => fetchHistory()}>Retry</button>}
        >
          Make sure the server is running, then try again.
        </Notice>
      </div>
    )
  }

  if (history.length === 0) {
    return (
      <div className="px-4 py-2 text-[13px]" style={{ color: 'var(--color-text-secondary)' }}>
        <p>No checks yet</p>
        <p className="rc-hint">Start a check to see history</p>
      </div>
    )
  }

  return (
    <div ref={scrollContainerRef} className="flex-1 overflow-y-auto px-2 pb-2">
      {groupedHistory.map((group) => {
        if (group.type === 'batch') {
          return (
            <BatchGroup
              key={group.batch_id}
              batchId={group.batch_id}
              batchLabel={group.batch_label}
              items={group.items}
              isCollapsed={collapsedBatches[group.batch_id] ?? false}
              onToggle={() => toggleBatchCollapse(group.batch_id)}
              selectedCheckId={selectedCheckId}
              onOpen={onOpen}
            />
          )
        }
        return (
          <HistoryItem
            key={group.item.id}
            item={group.item}
            isSelected={group.item.id === selectedCheckId}
            onOpen={onOpen}
          />
        )
      })}
      {hasOlder && (
        <button type="button" onClick={showOlder} disabled={isLoadingOlder} className="rc-btn rc-btn-ghost rc-control w-full">
          {isLoadingOlder ? 'Loading' : 'Show older checks'}
        </button>
      )}
    </div>
  )
}
