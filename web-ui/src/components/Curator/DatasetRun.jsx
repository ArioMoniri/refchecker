import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Button from '../common/Button'
import Modal from '../common/Modal'
import { ErrorText, Field, ProgressBar } from '../Research/ui'
import { apiError } from '../Research/format'
import { inputClass, inputStyle } from './inputs'
import { cancelCurationRun, deleteCurationRun, resumeDataset } from '../../utils/api'
import { collectLlmRequestFields, compactFields } from '../../utils/llmRequestFields'
import { useCuratorStore } from '../../stores/useCuratorStore'
import { StatusText } from './CellStatus'
import DatasetTable from './DatasetTable'
import ExportDialog from './ExportDialog'
import RetrievalTrace from './RetrievalTrace'
import SourcePane from './SourcePane'
import { FILTERS, countCells, draftIsEmpty, otherChoices, plural, runLabel, tableLines, usageText } from './model'
import { useCurationRun } from './useCurationRun'

const PAGE_SIZE = 200

/** New limits for a run that reached one; the same as --curate-max-tokens and --curate-max-usd. */
function LimitsDialog({ run, onResume, onClose }) {
  const [limits, setLimits] = useState({ max_tokens_per_run: run.options.max_tokens_per_run ?? '', max_usd_per_run: run.options.max_usd_per_run ?? '' })
  return (
    <Modal isOpen onClose={onClose} title="Resume with new limits">
      <form className="space-y-4 text-sm" onSubmit={(e) => { e.preventDefault(); onResume(limits) }}>
        <p>{run.summary.reason} Finished papers and stored answers are kept and not paid for again.</p>
        {[['max_tokens_per_run', 'Stop after this many tokens', 1], ['max_usd_per_run', 'Stop at this cost in USD', 0.01]].map(([name, label, step]) => (
          <Field key={name} label={label} htmlFor={`resume-${name}`}>
            <input id={`resume-${name}`} type="number" min={0} step={step} className={inputClass} style={inputStyle} value={limits[name]}
              onChange={(e) => setLimits({ ...limits, [name]: e.target.value })} />
          </Field>
        ))}
        <p style={{ color: 'var(--color-text-secondary)' }}>The limits count the whole run, with what it has used so far. Leave a field empty for no limit.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="submit">Resume</Button>
        </div>
      </form>
    </Modal>
  )
}

export default function DatasetRun({ runId, wide, onDeleted, onStatusChange, runsButton }) {
  const { run, rows, error: loadError, active, offline, reload } = useCurationRun('dataset', runId)
  const { startDraft, draft, moveFocus, focusMoved } = useCuratorStore()
  const [filter, setFilter] = useState('all')
  const [paperId, setPaperId] = useState('')
  const [page, setPage] = useState(0)
  const [cell, setCell] = useState(null)
  const [paneOpen, setPaneOpen] = useState(false)
  const [dialog, setDialog] = useState(null) // 'export' | 'stop' | 'delete' | 'limits' | 'replace' | { paper } | { choose }
  const [stopping, setStopping] = useState(false)
  const [error, setError] = useState(null)
  const root = useRef(null)
  const heading = useRef(null)

  const loaded = !!run
  useEffect(() => { if (moveFocus && loaded) { heading.current?.focus(); focusMoved() } }, [moveFocus, loaded, focusMoved])
  useEffect(() => { setCell(null); setPaneOpen(false); setFilter('all'); setPaperId(''); setPage(0); setError(null) }, [runId])
  useEffect(() => { if (!active) setStopping(false) }, [active])
  const status = run?.status
  useEffect(() => { if (status) onStatusChange?.() }, [status, onStatusChange])

  const fields = useMemo(() => run?.schema?.fields || [], [run])
  const papers = useMemo(() => {
    const steps = Object.fromEntries((run?.progress?.working || []).map((item) => [item.paper_id, item.step]))
    return (run?.papers || []).map((paper) => {
      if (active && steps[paper.paper_id]) return { ...paper, step: steps[paper.paper_id] }
      // Stopped earlier and now in line again.
      return active && paper.status === 'cancelled' ? { ...paper, status: 'queued', reason: '' } : paper
    })
  }, [run, active])
  const lines = useMemo(() => tableLines(papers, rows, { filter, paperId }), [papers, rows, filter, paperId])
  const counts = useMemo(() => countCells(rows, paperId), [rows, paperId])
  const pages = Math.max(1, Math.ceil(lines.length / PAGE_SIZE))
  const shownPage = Math.min(page, pages - 1)
  const visible = lines.slice(shownPage * PAGE_SIZE, (shownPage + 1) * PAGE_SIZE)

  /** Previous or next cell that the current filter shows. */
  const step = useCallback((direction) => {
    const statuses = FILTERS.find((item) => item.id === filter)?.statuses
    const cells = lines.filter((line) => line.kind === 'row').flatMap((line) => fields
      .filter((f) => !statuses || statuses.includes(line.row.cells[f.name].status))
      .map((f) => ({ rowId: line.key, field: f.name, paperId: line.paper.paper_id })))
    const index = cells.findIndex((item) => item.rowId === cell?.rowId && item.field === cell?.field)
    const next = cells[index + direction]
    if (!next) return
    setPage(Math.floor(lines.findIndex((line) => line.key === next.rowId) / PAGE_SIZE))
    setCell(next)
  }, [cell, fields, filter, lines])

  const act = async (action, after) => {
    setError(null)
    setDialog(null)
    try {
      await action()
      after?.()
    } catch (e) {
      setError(apiError(e, 'That did not work'))
    }
  }
  // Resuming removes the button or dialog that was used, so the focus goes to the name of the run.
  const focusHeading = () => requestAnimationFrame(() => heading.current?.focus())
  const resume = (options = {}) => {
    focusHeading()
    return act(async () => {
      const { fields: llm } = collectLlmRequestFields()
      await resumeDataset(runId, compactFields({ ...options, llm_config_id: llm.llm_config_id, llm_provider: llm.llm_provider,
        llm_model: llm.llm_model, api_key: llm.api_key }))
      await reload()
    })
  }
  const duplicate = () => startDraft({ title: `${run.label} (copy)`, schema: run.schema,
    papers: papers.filter((paper) => paper.spec).map((paper) => ({ spec: paper.spec, title: paper.title })),
    missingFiles: papers.flatMap((paper) => paper.upload_names || []) })
  const focusTable = () => root.current?.querySelector('[role="gridcell"][tabindex="0"]')?.focus()
  const closePane = () => { setPaneOpen(false); requestAnimationFrame(focusTable) }
  const onKeyDown = (e) => {
    if (e.key === 'F6' && paneOpen) {
      e.preventDefault()
      const pane = root.current?.querySelector('#curator-source')
      if (pane?.contains(document.activeElement)) focusTable()
      else pane?.focus()
    } else if (e.key === 'Escape' && paneOpen && !dialog) { e.stopPropagation(); closePane() }
  }

  if (!run) return <div className="p-6 text-sm" style={{ color: 'var(--color-text-secondary)' }}>{loadError ? <ErrorText>{loadError}</ErrorText> : 'Loading table'}</div>

  const { summary, progress = {} } = run
  const states = summary.paper_states
  const retryable = summary.retryable
  const unfinished = states.cancelled + states.queued
  const working = progress.working?.[0]
  const budget = summary.status === 'budget_reached'
  const usage = usageText(active && progress.usage ? progress.usage : summary.usage)
  const noted = papers.filter((paper) => paper.rows > 0 && (paper.warnings?.length || paper.status === 'partly_read'))
  const chosen = active ? [] : papers.filter((paper) => paper.rows > 0 && otherChoices(paper).length > 0)
  const starred = lines.some((line) => line.kind === 'row' && line.row.warnings.length > 0)
  const place = papers.find((paper) => paper.paper_id === working?.paper_id)

  return (
    <div ref={root} className="h-full flex flex-col min-w-0" onKeyDown={onKeyDown}>
      <div className="flex items-center gap-2 px-4 border-b flex-shrink-0" style={{ minHeight: 56, borderColor: 'var(--color-border)' }}>
        {runsButton}
        <h2 ref={heading} tabIndex={-1} className="text-base font-semibold truncate focus:outline-none">{run.label}</h2>
        <StatusText>{runLabel(run, summary.outcome)}</StatusText>
        <span className="flex-1 text-xs truncate text-right" style={{ color: 'var(--color-text-secondary)' }} title={usage}>{usage}</span>
        {active && <Button type="button" size="sm" variant="outline" disabled={stopping} onClick={() => setDialog('stop')}>{stopping ? 'Stopping' : 'Stop'}</Button>}
        {!active && unfinished > 0 && <Button type="button" size="sm" variant="outline" onClick={() => (budget ? setDialog('limits') : resume())}>Resume</Button>}
        {!active && unfinished === 0 && retryable > 0 && <Button type="button" size="sm" variant="outline" onClick={() => resume({ retry_failed: true })}>Retry {plural(retryable, 'paper')}</Button>}
        <Button type="button" size="sm" variant="outline" onClick={() => (draft && !draftIsEmpty(draft) ? setDialog('replace') : duplicate())} title="Copies the fields and identifiers. Uploaded files must be added again, and the copy reads all papers again.">Duplicate and edit</Button>
        <Button type="button" size="sm" variant="ghost" disabled={active} onClick={() => setDialog('delete')}>Delete</Button>
        <Button type="button" size="sm" disabled={!summary.rows} onClick={() => setDialog('export')}>Export</Button>
      </div>
      <div className="px-4 py-1 flex-shrink-0 text-sm" style={{ minHeight: 48 }} aria-live="polite">
        {active ? (
          <ProgressBar completed={progress.completed || 0} total={progress.total || papers.length}
            label={stopping ? 'Stopping after the current request' : working ? `${place?.title || place?.label || working.paper_id}: ${working.step}` : 'Waiting to start'} />
        ) : (
          <>
            <p>
              {plural(summary.rows, 'row')} from {summary.papers_with_rows.toLocaleString()} of {plural(summary.papers, 'paper')}. {plural(summary.cells.verified, 'value')} found in source, {summary.cells.unverified + summary.cells.conflict} not verified, {summary.cells.not_found} with no value reported.
              {states.failed + states.no_text > 0 && ` ${plural(states.failed + states.no_text, 'paper')} gave no rows.`}
              {unfinished > 0 && ` ${plural(unfinished, 'paper')} not finished; finished rows are kept.`}
              {(run.error || summary.reason) && ` ${run.error || summary.reason}`}
            </p>
            <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
              {run.meaning}{starred && ' A * marks a row with a note; select one of its cells to read it.'}
            </p>
            {noted.length > 0 && (
              <details className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                <summary className="cursor-pointer">Notes on what was read, {plural(noted.length, 'paper')}</summary>
                <ul className="py-1 space-y-1 overflow-y-auto" style={{ maxHeight: 120 }}>
                  {noted.map((paper) => (
                    <li key={paper.paper_id}>{paper.title || paper.label}: {[paper.reason, ...(paper.warnings || [])].filter(Boolean).map((text) => text.replace(/\.$/, '')).join('. ')}.</li>
                  ))}
                </ul>
              </details>
            )}
          </>
        )}
        {chosen.map((paper) => (
          <p key={paper.paper_id} className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            You entered &quot;{paper.entered}&quot; and chose {paper.title || paper.label}.{' '}
            <Button type="button" size="sm" variant="ghost" aria-label={`Choose another paper for ${paper.entered}`} onClick={() => setDialog({ choose: paper })}>Choose another paper</Button>
          </p>
        ))}
        {offline && <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>Live updates lost. Checking every few seconds.</p>}
        <ErrorText>{error || loadError}</ErrorText>
      </div>
      <div className="flex flex-wrap items-center gap-2 px-4 border-b flex-shrink-0" style={{ minHeight: 44, borderColor: 'var(--color-border)' }}>
        {FILTERS.map((item) => (
          <button key={item.id} type="button" aria-pressed={filter === item.id} onClick={() => { setFilter(item.id); setPage(0) }}
            className="px-3 py-1 rounded-full text-xs rc-control tabular-nums"
            style={{ minHeight: 28, border: '1px solid var(--color-border)', color: 'var(--color-text-primary)', backgroundColor: filter === item.id ? 'var(--color-bg-tertiary)' : 'transparent', fontWeight: filter === item.id ? 600 : 400 }}>
            {item.label} {counts[item.id].toLocaleString()}
          </button>
        ))}
        <label className="flex items-center gap-2 text-xs ml-auto" style={{ color: 'var(--color-text-secondary)' }}>
          Paper
          <select value={paperId} onChange={(e) => { setPaperId(e.target.value); setPage(0) }} className="px-2 py-1 rounded-lg"
            style={{ maxWidth: 220, backgroundColor: 'var(--color-bg-primary)', color: 'var(--color-text-primary)', border: '1px solid var(--color-border)' }}>
            <option value="">All papers</option>
            {papers.map((paper) => <option key={paper.paper_id} value={paper.paper_id}>{paper.title || paper.label}</option>)}
          </select>
        </label>
        {pages > 1 && (
          <span className="flex items-center gap-1 text-xs">
            <Button type="button" size="sm" variant="ghost" disabled={shownPage === 0} onClick={() => setPage(shownPage - 1)}>Previous rows</Button>
            {shownPage + 1} of {pages}
            <Button type="button" size="sm" variant="ghost" disabled={shownPage === pages - 1} onClick={() => setPage(shownPage + 1)}>Next rows</Button>
          </span>
        )}
      </div>
      <div className="flex-1 flex min-h-0">
        <div className="flex-1 overflow-auto min-w-0">
          {lines.length ? (
            <DatasetTable fields={fields} lines={visible} offset={shownPage * PAGE_SIZE} total={lines.length} active={cell} onActive={setCell}
              onOpen={(next) => { setCell(next); setPaneOpen(true) }} onShowSteps={(paper) => setDialog({ paper })} onChoose={active ? undefined : (paper) => setDialog({ choose: paper })} paperWidth={wide ? 220 : 150} />
          ) : (
            <p className="p-4 text-sm">No cells with this status. <Button type="button" size="sm" variant="ghost" onClick={() => { setFilter('all'); setPaperId('') }}>Show all</Button></p>
          )}
        </div>
        {paneOpen && cell && (
          <SourcePane runId={runId} cellRef={cell} paper={papers.find((paper) => paper.paper_id === cell.paperId)} rowNotes={lines.find((line) => line.key === cell.rowId)?.row?.warnings} onStep={step} onClose={closePane} width={wide ? 520 : 460} />
        )}
      </div>

      {dialog === 'limits' && (
        <LimitsDialog run={run} onClose={() => setDialog(null)}
          onResume={(limits) => resume({ max_tokens_per_run: Number(limits.max_tokens_per_run) || 0, max_usd_per_run: Number(limits.max_usd_per_run) || 0 })} />
      )}
      <Modal isOpen={dialog === 'replace'} onClose={() => setDialog(null)} title="Replace the setup in progress?">
        <p className="text-sm mb-4">You have an unfinished new dataset{draft?.table.title ? `, "${draft.table.title}"` : ''}. Its fields and papers will be replaced by this copy.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => setDialog(null)}>Keep it</Button>
          <Button type="button" onClick={duplicate}>Replace</Button>
        </div>
      </Modal>
      <Modal isOpen={!!dialog?.choose} onClose={() => setDialog(null)} title="Choose the paper" size="xl">
        {dialog?.choose && (
          <div className="space-y-3 text-sm overflow-y-auto" style={{ maxHeight: '60vh' }}>
            <p>
              You entered &quot;{dialog.choose.entered || dialog.choose.spec}&quot;. These works have a similar title. The one you choose is searched and read; other papers are kept.
              {dialog.choose.rows > 0 && ` The ${plural(dialog.choose.rows, 'row')} from ${dialog.choose.spec} will be removed.`}
            </p>
            <ul className="space-y-3">
              {otherChoices(dialog.choose).map((item) => (
                <li key={item.spec} className="flex items-start gap-3">
                  <Button type="button" size="sm" variant="outline" className="whitespace-nowrap flex-shrink-0" aria-label={`Use this paper: ${item.title}`}
                    onClick={() => resume({ choose: { paper_id: dialog.choose.paper_id, spec: item.spec } })}>Use this paper</Button>
                  <span>{item.title} ({[item.authors?.[0], item.year].filter(Boolean).join(', ')}) {item.spec}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </Modal>
      {dialog === 'export' && <ExportDialog run={run} onClose={() => setDialog(null)} />}
      <Modal isOpen={dialog === 'stop'} onClose={() => setDialog(null)} title="Stop this run?">
        <p className="text-sm mb-4">The request in progress will finish first. Finished rows are kept, and you can resume later.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => setDialog(null)}>Keep running</Button>
          <Button type="button" onClick={() => act(() => cancelCurationRun(runId), () => setStopping(true))}>Stop run</Button>
        </div>
      </Modal>
      <Modal isOpen={dialog === 'delete'} onClose={() => setDialog(null)} title={`Delete "${run.label}"?`}>
        <p className="text-sm mb-4">Its table and source files are removed from this app. Exports you saved are not affected.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => setDialog(null)}>Cancel</Button>
          <Button type="button" variant="danger" onClick={() => act(() => deleteCurationRun(runId), onDeleted)}>Delete</Button>
        </div>
      </Modal>
      <Modal isOpen={!!dialog?.paper} onClose={() => setDialog(null)} title="Steps tried" size="xl">
        {dialog?.paper && (
          <div className="overflow-y-auto" style={{ maxHeight: '60vh' }}>
            <RetrievalTrace trace={dialog.paper.trace} supplements={dialog.paper.supplements} warnings={dialog.paper.warnings} />
          </div>
        )}
      </Modal>
    </div>
  )
}
