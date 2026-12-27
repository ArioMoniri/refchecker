import { useCallback, useEffect, useState } from 'react'
import { listResearchRuns } from '../../utils/api'
import { useResearchStore } from '../../stores/useResearchStore'
import ResearchRunForm from './ResearchRunForm'
import ResearchRunView from './ResearchRunView'
import BenchmarkView, { BenchmarkUpload } from './BenchmarkView'
import { ScoreRaterSheets } from './ValidationTools'
import { ACTIVE_STATUSES, apiError, formatCount, formatTimestamp } from './format'
import { Card, ErrorText, SectionTitle, StatusBadge } from './ui'

const TABS = [
  { id: 'research', label: 'Research exports' },
  { id: 'benchmark', label: 'Benchmark' },
]

const LIST_REFRESH_MS = 5000

function RunList({ runs, selectedRunId, onSelect, newLabel }) {
  return (
    <nav className="flex flex-col gap-1" aria-label="Runs">
      <button
        type="button"
        onClick={() => onSelect(null)}
        className="text-left px-3 py-2 rounded-md text-sm font-medium transition-colors hover:bg-[var(--color-bg-tertiary)]"
        style={{
          color: 'var(--color-accent)',
          backgroundColor: selectedRunId === null ? 'var(--color-bg-tertiary)' : 'transparent',
        }}
      >
        + {newLabel}
      </button>
      {runs.map((run) => {
        const progress = run.progress || {}
        const total = progress.total ?? run.total_papers ?? run.total_items
        return (
          <button
            key={run.run_id}
            type="button"
            onClick={() => onSelect(run.run_id)}
            className="text-left px-3 py-2 rounded-md transition-colors hover:bg-[var(--color-bg-tertiary)]"
            style={{ backgroundColor: selectedRunId === run.run_id ? 'var(--color-bg-tertiary)' : 'transparent' }}
          >
            <div className="text-sm truncate" style={{ color: 'var(--color-text-primary)' }}>
              {run.label || run.run_id.slice(0, 8)}
            </div>
            <div className="flex items-center gap-2 mt-0.5 text-xs" style={{ color: 'var(--color-text-muted)' }}>
              <StatusBadge status={run.status} />
              {ACTIVE_STATUSES.has(run.status) && total
                ? <span>{formatCount(progress.completed || 0)}/{formatCount(total)}</span>
                : <span className="truncate">{formatTimestamp(run.created_at)}</span>}
            </div>
          </button>
        )
      })}
    </nav>
  )
}

/**
 * Research exports and benchmarks: the web/desktop counterpart of
 * `--research-export`, `--validation-sample`, `--validation-score` and
 * `--benchmark`. Every action calls the same shared core as the CLI; runs and
 * files belong to the signed-in user.
 */
export default function ResearchPanel() {
  const { isOpen, tab, selectedRunId, refreshToken, close, setTab, selectRun } = useResearchStore()
  const [runs, setRuns] = useState([])
  const [error, setError] = useState(null)

  const load = useCallback(async () => {
    try {
      const res = await listResearchRuns(tab)
      setRuns(res.data.runs || [])
      setError(null)
    } catch (e) {
      setError(apiError(e, 'Could not load runs'))
    }
  }, [tab])

  useEffect(() => {
    if (isOpen) load()
  }, [isOpen, load, refreshToken])

  // Keep list badges current while something is running.
  const anyActive = runs.some((run) => ACTIVE_STATUSES.has(run.status))
  useEffect(() => {
    if (!isOpen || !anyActive) return undefined
    const timer = setInterval(load, LIST_REFRESH_MS)
    return () => clearInterval(timer)
  }, [isOpen, anyActive, load])

  useEffect(() => {
    if (!isOpen) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') close()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [isOpen, close])

  if (!isOpen) return null

  const onCreated = (run) => {
    selectRun(run.run_id)
    load()
  }
  const onDeleted = () => {
    selectRun(null)
    load()
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center"
      style={{ backgroundColor: 'rgba(0, 0, 0, 0.6)' }}
      onClick={close}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Research and benchmark"
        className="rounded-2xl shadow-2xl overflow-hidden flex flex-col"
        style={{
          backgroundColor: 'var(--color-bg-secondary)',
          width: '1040px',
          maxWidth: '95vw',
          height: '760px',
          maxHeight: '95vh',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between px-5 py-3 border-b" style={{ borderColor: 'var(--color-border)' }}>
          <h2 className="text-base font-semibold" style={{ color: 'var(--color-text-primary)' }}>
            Research &amp; Benchmark
          </h2>
          <button
            type="button"
            onClick={close}
            aria-label="Close research panel"
            className="text-sm px-2 py-1 rounded-lg transition-colors hover:bg-[var(--color-bg-tertiary)]"
            style={{ color: 'var(--color-text-secondary)' }}
          >
            ✕
          </button>
        </div>

        <div className="flex gap-1 px-5 pt-3" role="tablist">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              role="tab"
              aria-selected={tab === t.id}
              onClick={() => setTab(t.id)}
              className="px-3 py-1.5 text-sm rounded-lg transition-colors"
              style={{
                backgroundColor: tab === t.id ? 'var(--color-accent)' : 'transparent',
                color: tab === t.id ? 'var(--color-on-accent)' : 'var(--color-text-secondary)',
              }}
            >
              {t.label}
            </button>
          ))}
        </div>

        <div className="flex flex-1 min-h-0 gap-4 px-5 py-4">
          <div className="w-56 flex-shrink-0 overflow-y-auto">
            <RunList
              runs={runs}
              selectedRunId={selectedRunId}
              onSelect={selectRun}
              newLabel={tab === 'research' ? 'New research export' : 'New benchmark'}
            />
            <ErrorText>{error}</ErrorText>
          </div>
          <div className="flex-1 min-w-0 overflow-y-auto pr-1">
            {tab === 'research' && selectedRunId && (
              <ResearchRunView key={selectedRunId} runId={selectedRunId} onDeleted={onDeleted} />
            )}
            {tab === 'research' && !selectedRunId && (
              <div className="space-y-4">
                <Card>
                  <SectionTitle>New research export</SectionTitle>
                  <ResearchRunForm onStarted={onCreated} />
                </Card>
                <ScoreRaterSheets />
              </div>
            )}
            {tab === 'benchmark' && selectedRunId && (
              <BenchmarkView key={selectedRunId} runId={selectedRunId} onDeleted={onDeleted} />
            )}
            {tab === 'benchmark' && !selectedRunId && <BenchmarkUpload onCreated={onCreated} />}
          </div>
        </div>
      </div>
    </div>
  )
}
