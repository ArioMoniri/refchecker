import { useCallback, useEffect, useRef, useState } from 'react'
import { listResearchRuns } from '../../utils/api'
import { useResearchStore } from '../../stores/useResearchStore'
import ResearchRunForm from './ResearchRunForm'
import ResearchRunView from './ResearchRunView'
import BenchmarkView, { BenchmarkUpload } from './BenchmarkView'
import { ScoreRaterSheets } from './ValidationTools'
import { ACTIVE_STATUSES, apiError, formatCount, formatTimestamp } from './format'
import GlassDialog from '../common/GlassDialog'
import Icon from '../common/Icon'
import SegmentedControl from '../common/SegmentedControl'
import { Card, ErrorText, SectionTitle, StatusBadge } from './ui'

const TABS = [
  { id: 'research', label: 'Research exports' },
  { id: 'benchmark', label: 'Benchmark' },
]

const LIST_REFRESH_MS = 5000

function RunList({ runs, selectedRunId, onSelect, newLabel }) {
  return (
    <nav className="flex flex-col gap-1" aria-label="Runs">
      <button type="button" onClick={() => onSelect(null)} className="rc-nav-item" aria-current={selectedRunId === null ? 'page' : undefined}>
        <Icon name="plus" size={16} />
        {newLabel}
      </button>
      {runs.map((run) => {
        const progress = run.progress || {}
        const total = progress.total ?? run.total_papers ?? run.total_items
        return (
          <button
            key={run.run_id}
            type="button"
            onClick={() => onSelect(run.run_id)}
            className="rc-run-item"
            aria-current={selectedRunId === run.run_id ? 'page' : undefined}
          >
            <div className="text-[13px] truncate" style={{ color: 'var(--color-text-primary)' }}>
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
  const { isOpen, tab, selectedRunId, refreshToken, shownRun, close, setTab, selectRun } = useResearchStore()
  const [loaded, setRuns] = useState([])
  const runs = loaded.map((run) => (run.run_id === shownRun?.run_id ? { ...run, status: shownRun.status, progress: shownRun.progress } : run))
  const shownTab = useRef(tab)
  const [error, setError] = useState(null)

  const load = useCallback(async () => {
    try {
      const res = await listResearchRuns(tab)
      if (shownTab.current !== tab) return // the answer for the other tab
      setRuns(res.data.runs || [])
      setError(null)
    } catch (e) {
      if (shownTab.current === tab) setError(apiError(e, 'Could not load runs'))
    }
  }, [tab])

  useEffect(() => { shownTab.current = tab; setRuns([]) }, [tab])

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
    <GlassDialog
      open
      onOpenChange={(next) => { if (!next) close() }}
      closeOnBackdropClick
      size="xl"
      height={760}
      title="Research & Benchmark"
      closeLabel="Close research panel"
      headerExtra={(
        <SegmentedControl
          semantics="tabs"
          aria-label="Tool"
          size="sm"
          value={tab}
          onValueChange={setTab}
          items={TABS.map((t) => ({ value: t.id, label: t.label }))}
        />
      )}
      nav={(
        <>
          <RunList
            runs={runs}
            selectedRunId={selectedRunId}
            onSelect={selectRun}
            newLabel={tab === 'research' ? 'New research export' : 'New benchmark'}
          />
          <ErrorText>{error}</ErrorText>
        </>
      )}
    >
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
    </GlassDialog>
  )
}
