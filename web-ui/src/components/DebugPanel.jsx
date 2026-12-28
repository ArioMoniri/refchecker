import { useEffect, useRef, useState } from 'react'
import { useDebugStore } from '../stores/useDebugStore'
import { useAuthStore } from '../stores/useAuthStore'
import { clearCache, clearDatabase } from '../utils/api'
import Icon from './common/Icon'
import Notice from './common/Notice'
import { useConfirm } from './common/useConfirm'

/**
 * Debug log panel that shows real-time logs.
 * Only visible to admin users in multi-user mode.
 */
export default function DebugPanel() {
  const { user, multiuser } = useAuthStore()
  const { logs, isEnabled, isVisible, filter, toggleEnabled, toggleVisible, setFilter, clearLogs } = useDebugStore()
  const [clearing, setClearing] = useState(null)
  const [notice, setNotice] = useState(null)
  const [confirm, confirmDialog] = useConfirm()
  const logsEndRef = useRef(null)

  // Auto-scroll to bottom when new logs arrive
  useEffect(() => {
    if (isVisible && logsEndRef.current) {
      logsEndRef.current.scrollIntoView({ block: 'nearest' })
    }
  }, [logs, isVisible])

  // In multi-user mode, only admins can see the debug panel
  if (multiuser && !user?.is_admin) {
    return null
  }

  const filteredLogs = logs.filter(log => {
    if (filter === 'all') return true
    return log.level.toLowerCase() === filter
  })

  const levelColor = {
    ERROR: 'var(--color-error)',
    WARN: 'var(--color-warning)',
    INFO: 'var(--color-text-primary)',
  }

  const handleClearCache = async () => {
    const ok = await confirm({
      title: 'Clear the verification cache?',
      description: 'Every saved lookup is removed. Your check history is kept.',
      actionLabel: 'Clear cache',
      destructive: true,
    })
    if (!ok) return
    setClearing('cache')
    setNotice(null)
    try {
      await clearCache()
      setNotice({ tone: 'success', text: 'The verification cache is empty.' })
    } catch (err) {
      setNotice({ tone: 'error', text: `Couldn't clear the cache. ${err.response?.data?.detail || err.message}` })
    } finally {
      setClearing(null)
    }
  }

  const handleClearDatabase = async () => {
    const ok = await confirm({
      title: 'Clear all data?',
      description: "This removes the cache and your check history. This can't be undone.",
      actionLabel: 'Clear data',
      destructive: true,
    })
    if (!ok) return
    setClearing('database')
    setNotice(null)
    try {
      await clearDatabase()
      // Reload to refresh history panel
      window.location.reload()
    } catch (err) {
      setNotice({ tone: 'error', text: `Couldn't clear the data. ${err.response?.data?.detail || err.message}` })
    } finally {
      setClearing(null)
    }
  }

  if (!isVisible) {
    // The help menu opens this panel. While logging is on, a small button stays
    // on screen so the log is one click away.
    if (!isEnabled) return null
    return (
      <button
        type="button"
        onClick={toggleVisible}
        className="fixed z-[20] rc-btn rc-btn-outline rc-control"
        style={{ bottom: 24, right: 80, height: 40 }}
        title="Show debug panel"
      >
        <Icon name="code" /> Debug
      </button>
    )
  }

  return (
    <section
      aria-label="Debug log"
      className="fixed bottom-4 right-4 w-[640px] max-w-[90vw] rc-card overflow-hidden flex flex-col"
      style={{ maxHeight: '50vh', zIndex: 'var(--z-drawer)', boxShadow: 'var(--shadow-float)' }}
    >
      {confirmDialog}
      <div className="flex items-center justify-between flex-wrap gap-2 px-3 py-2 border-b">
        <div className="flex items-baseline gap-2">
          <h2 className="rc-section-title">Debug log</h2>
          <span className="rc-hint tabular-nums">{filteredLogs.length} {filteredLogs.length === 1 ? 'entry' : 'entries'}</span>
        </div>
        <div className="flex items-center gap-1.5 flex-wrap">
          <select value={filter} onChange={(e) => setFilter(e.target.value)} className="rc-select rc-select-sm" aria-label="Log level">
            <option value="all">All levels</option>
            <option value="error">Errors</option>
            <option value="warn">Warnings</option>
            <option value="info">Info</option>
            <option value="debug">Debug</option>
          </select>
          <button type="button" onClick={toggleEnabled} aria-pressed={isEnabled} className="rc-btn rc-btn-outline rc-control">
            {isEnabled ? 'Stop logging' : 'Start logging'}
          </button>
          <button type="button" onClick={clearLogs} className="rc-btn rc-btn-ghost rc-control">Clear log</button>
          <button type="button" onClick={handleClearCache} disabled={clearing !== null} className="rc-btn rc-btn-ghost rc-control" title="Clear verification cache">
            {clearing === 'cache' ? 'Clearing' : 'Clear cache'}
          </button>
          <button type="button" onClick={handleClearDatabase} disabled={clearing !== null} className="rc-btn rc-btn-danger rc-control" title="Clear all data (cache + history)">
            {clearing === 'database' ? 'Clearing' : 'Clear all data'}
          </button>
          <button type="button" onClick={toggleVisible} className="rc-iconbtn rc-control" aria-label="Close debug panel" title="Close debug panel">
            <Icon name="close" />
          </button>
        </div>
      </div>
      {notice && <Notice tone={notice.tone} className="m-2" onDismiss={() => setNotice(null)}>{notice.text}</Notice>}

      <div className="overflow-y-auto font-mono text-xs min-h-0">
        {!isEnabled && filteredLogs.length === 0 ? (
          <p className="p-4 rc-hint">Logging is off. Start logging, then repeat the step you want to record.</p>
        ) : filteredLogs.length === 0 ? (
          <p className="p-4 rc-hint">No entries yet.</p>
        ) : (
          filteredLogs.map(log => (
            <div key={log.id} className="px-3 py-1 border-b">
              <div className="flex items-start gap-2">
                <span className="shrink-0" style={{ color: 'var(--color-text-muted)' }}>{log.timestamp.split('T')[1].split('.')[0]}</span>
                <span className="shrink-0 w-12" style={{ color: levelColor[log.level] || 'var(--color-text-muted)' }}>{log.level}</span>
                <span className="shrink-0" style={{ color: 'var(--color-text-secondary)' }}>{log.component}</span>
                <span className="break-all">{log.message}</span>
              </div>
              {log.data && (
                <pre className="mt-1 ml-24 whitespace-pre-wrap break-all" style={{ color: 'var(--color-text-secondary)', fontSize: 11 }}>{log.data}</pre>
              )}
            </div>
          ))
        )}
        <div ref={logsEndRef} />
      </div>
    </section>
  )
}
