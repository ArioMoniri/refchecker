import { useCallback, useEffect, useState } from 'react'
import Button from '../common/Button'
import { ErrorText } from '../Research/ui'
import { STATUS_LABELS, apiError, formatTimestamp } from '../Research/format'
import { listCurationRuns } from '../../utils/api'
import { useCuratorStore } from '../../stores/useCuratorStore'
import DatasetRun from './DatasetRun'
import DatasetSetup from './DatasetSetup'
import { plural } from './model'

function RunList({ runs, selected, onSelect, onNew }) {
  return (
    <div className="p-2 space-y-2">
      <Button type="button" variant="outline" size="sm" className="w-full" onClick={onNew}>New dataset</Button>
      <ul className="space-y-1">
        {runs.map((run) => (
          <li key={run.run_id}>
            <button type="button" aria-current={selected === run.run_id || undefined} onClick={() => onSelect(run.run_id)}
              className="w-full text-left px-2 py-2 rounded-lg text-sm rc-control hover:bg-[var(--color-bg-tertiary)]"
              style={{ backgroundColor: selected === run.run_id ? 'var(--color-bg-tertiary)' : 'transparent', color: 'var(--color-text-primary)' }}>
              <span className="block truncate">{run.label}</span>
              <span className="block text-xs truncate" style={{ color: 'var(--color-text-secondary)' }}>
                {STATUS_LABELS[run.status] || run.status}, {plural(run.papers_total || 0, 'paper')}, {formatTimestamp(run.created_at)}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** Fields, papers and results of the user's datasets. */
export default function DatasetsView({ wide }) {
  const { datasetRunId, draft, openDataset, startDraft } = useCuratorStore()
  const [runs, setRuns] = useState(null)
  const [error, setError] = useState(null)
  const [popover, setPopover] = useState(false)

  const load = useCallback(async () => {
    try {
      const res = await listCurationRuns('dataset')
      setRuns(res.data.runs)
      setError(null)
    } catch (e) {
      setError(apiError(e, 'The list could not be loaded'))
    }
  }, [])
  useEffect(() => { load() }, [load, datasetRunId])

  const list = (
    <RunList runs={runs || []} selected={draft ? null : datasetRunId}
      onSelect={(id) => { setPopover(false); openDataset(id) }} onNew={() => { setPopover(false); startDraft() }} />
  )
  const runsButton = !wide && (
    <span className="relative" onKeyDown={(e) => { if (e.key === 'Escape' && popover) { e.stopPropagation(); setPopover(false) } }}>
      <Button type="button" size="sm" variant="outline" aria-expanded={popover} onClick={() => setPopover(!popover)}>Runs</Button>
      {popover && (
        <span className="absolute left-0 mt-1 rounded-lg shadow-xl overflow-y-auto block curator-reveal" style={{ width: 280, maxHeight: '60vh', zIndex: 10, backgroundColor: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)' }}>{list}</span>
      )}
    </span>
  )

  return (
    <div className="h-full flex min-w-0">
      {wide && (
        <nav aria-label="Datasets" className="border-r overflow-y-auto flex-shrink-0" style={{ width: 220, borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-secondary)' }}>
          {list}
        </nav>
      )}
      <div className="flex-1 min-w-0">
        {draft ? <DatasetSetup /> : datasetRunId ? (
          <DatasetRun runId={datasetRunId} wide={wide} runsButton={runsButton} onStatusChange={load} onDeleted={() => { useCuratorStore.setState({ datasetRunId: null }); load() }} />
        ) : (
          <div className="p-6 space-y-3">
            {runsButton}
            <ErrorText>{error}</ErrorText>
            {runs?.length === 0 && (
              <p className="text-sm" style={{ color: 'var(--color-text-secondary)', maxWidth: 560 }}>
                No datasets yet. Define the fields you want, add papers, and each value comes back with the text it was taken from.
              </p>
            )}
            {runs?.length > 0 && <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>Choose a dataset, or start a new one.</p>}
            {(!wide || runs?.length === 0) && <Button type="button" onClick={() => startDraft()}>New dataset</Button>}
          </div>
        )}
      </div>
    </div>
  )
}
