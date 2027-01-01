import { useState } from 'react'
import Button from '../common/Button'
import { cancelResearchRun, deleteResearchRun, getResearchRun, resumeResearchRun } from '../../utils/api'
import { appendFields, collectLlmRequestFields } from '../../utils/llmRequestFields'
import { useRun } from './useRun'
import {
  apiError,
  formatCount,
  formatDuration,
  formatPercent,
  formatTimestamp,
  isActive,
} from './format'
import {
  Card,
  Checkbox,
  ErrorText,
  FileDownloads,
  FlagNote,
  ProgressBar,
  SectionTitle,
  Stat,
  StatusBadge,
} from './ui'
import { inputClass, retryFailedValue } from './requests'
import { MakeValidationSheet, ScoreRaterSheets, ValidationScore } from './ValidationTools'
import { useConfirm } from '../common/useConfirm'

const FILE_LABELS = {
  'references.csv': 'references.csv',
  'references.jsonl': 'references.jsonl',
  'papers.csv': 'papers.csv',
  'summary.json': 'summary.json',
  'summary.csv': 'summary.csv',
  'journals.csv': 'journals.csv',
  'manifest.json': 'manifest.json',
  'validation_sheet.csv': 'validation sheet (CSV)',
  'validation_key.json': 'validation key',
  'validation_result.json': 'validation result',
}

/** What the run could not look at, so that it does not pass for complete. */
function gapNotes(overall) {
  const notes = []
  const refused = overall.papers_source_unavailable || 0
  if (refused) {
    notes.push(`The reference lists of ${formatCount(refused)} ${refused === 1 ? 'paper' : 'papers'} could not be fetched `
      + '(rate limit or source unavailable). They may well have one: resume with "Retry failed papers".')
  }
  const share = overall.references_all ? (overall.not_checked || 0) / overall.references_all : 0
  if (share >= 0.03) {
    notes.push(`${formatCount(overall.not_checked)} of ${formatCount(overall.references_all)} references (${formatPercent(share)}) `
      + 'were never looked up, mostly because no title could be read.')
  }
  return notes
}

function OverallSummary({ summary }) {
  const overall = summary?.overall
  if (!overall) return null
  const strata = (summary.by_venue_year || []).filter((row) => row.venue || row.year)
  return (
    <Card>
      <SectionTitle>Summary</SectionTitle>
      {gapNotes(overall).map((note) => <div key={note} className="mb-2"><FlagNote note={note} /></div>)}
      <div className="grid gap-2 grid-cols-2 sm:grid-cols-4">
        <Stat label="Papers checked" value={`${formatCount(overall.papers_ok)} / ${formatCount(overall.papers_total)}`}
          sub={`${formatCount(overall.papers_failed)} failed · ${formatCount(overall.papers_no_references)} no references`} />
        <Stat label="References" value={formatCount(overall.references_all)}
          sub={`${formatCount(overall.references_academic_like)} academic-like`} />
        <Stat label="Verified" value={formatCount(overall.verified)} tone="var(--color-success)" />
        <Stat label="Not found" value={formatCount(overall.not_found)}
          sub={[
            `${formatCount(overall.indeterminate)} indeterminate`, `${formatCount(overall.not_checked)} not checked`,
            // Runs before export schema 6 have no such counts.
            overall.not_indexed_expected != null && `${formatCount(overall.not_indexed_expected)} indexing unlikely`,
            overall.not_a_public_work != null && `${formatCount(overall.not_a_public_work)} not public`,
          ].filter(Boolean).join(' · ')} />
        <Stat label="Flagged" value={formatCount(overall.flagged_all)} tone="var(--color-warning)"
          sub={`${formatPercent(overall.flag_rate_all_references)} of all references`} />
        <Stat label="Flagged (academic-like)" value={formatCount(overall.flagged_academic_like)}
          sub={formatPercent(overall.flag_rate_academic_like)} />
        <Stat label="With metadata errors" value={formatCount(overall.with_metadata_errors)} />
        <Stat label="Papers with ≥1 flag" value={formatCount(overall.papers_with_ge1_flag)}
          sub={`≥2: ${formatCount(overall.papers_with_ge2_flags)} · ≥4: ${formatCount(overall.papers_with_ge4_flags)}`} />
      </div>
      {strata.length > 1 && (
        <table className="w-full text-xs">
          <thead>
            <tr style={{ color: 'var(--color-text-secondary)' }}>
              <th className="text-left py-1">Venue</th>
              <th className="text-left py-1">Year</th>
              <th className="text-right py-1">Papers</th>
              <th className="text-right py-1">References</th>
              <th className="text-right py-1">Flagged</th>
              <th className="text-right py-1">Flag rate</th>
            </tr>
          </thead>
          <tbody style={{ color: 'var(--color-text-primary)' }}>
            {strata.map((row) => (
              <tr key={`${row.venue}-${row.year}`}>
                <td className="py-1">{row.venue || '—'}</td>
                <td>{row.year || '—'}</td>
                <td className="text-right">{formatCount(row.papers_ok)}</td>
                <td className="text-right">{formatCount(row.references_all)}</td>
                <td className="text-right">{formatCount(row.flagged_all)}</td>
                <td className="text-right">{formatPercent(row.flag_rate_all_references)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Card>
  )
}

function ResumeControls({ run, onResumed }) {
  const [retryFailed, setRetryFailed] = useState(!!run.options?.retry_failed)
  const [retryTransientOnly, setRetryTransientOnly] = useState(run.options?.retry_failed === 'transient')
  const [retryIndeterminate, setRetryIndeterminate] = useState(false)
  const [retrySources, setRetrySources] = useState('')
  const [contactEmail, setContactEmail] = useState('')
  const [ncbiKey, setNcbiKey] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  const resume = async () => {
    setBusy(true)
    setError(null)
    try {
      const formData = new FormData()
      appendFields(formData, {
        retry_failed: retryFailedValue(retryFailed, retryTransientOnly),
        retry_indeterminate: retryIndeterminate,
        retry_sources: retryIndeterminate ? retrySources.trim() || null : null,
        contact_email: contactEmail.trim() || null,
        ncbi_api_key: ncbiKey.trim() || null,
      })
      if (run.options?.no_llm) {
        appendFields(formData, { semantic_scholar_api_key: collectLlmRequestFields().fields.semantic_scholar_api_key })
      } else {
        appendFields(formData, collectLlmRequestFields().fields)
      }
      const res = await resumeResearchRun(run.run_id, formData)
      setContactEmail('')
      setNcbiKey('')
      onResumed?.(res.data)
    } catch (e) {
      setError(apiError(e, 'Could not resume the run'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <SectionTitle>Resume</SectionTitle>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        Finished papers are kept, and so are the references already checked in unfinished ones, as when
        re-running the same CLI command.
      </p>
      <Checkbox id="resume-retry-failed" label="Retry failed papers" checked={retryFailed} onChange={setRetryFailed} />
      <div className="pl-6">
        <Checkbox id="resume-retry-transient" label="Only rate-limited or unreachable sources"
          checked={retryTransientOnly} onChange={setRetryTransientOnly} disabled={!retryFailed}
          hint="Skip papers with no reference list; they would fail again." />
      </div>
      <Checkbox id="resume-retry-indeterminate" label="Retry indeterminate references" checked={retryIndeterminate}
        onChange={setRetryIndeterminate}
        hint="Re-check only the references a source could not answer for; every other row is kept." />
      <div className="pl-6">
        <input aria-label="Only where these sources failed" className={inputClass}
          placeholder="Only where these sources failed, e.g. semantic_scholar (optional)" value={retrySources}
          disabled={!retryIndeterminate} onChange={(e) => setRetrySources(e.target.value)} />
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        <input aria-label="Contact e-mail for this run" type="email" autoComplete="off" className={inputClass}
          placeholder="Contact e-mail (optional)" value={contactEmail}
          onChange={(e) => setContactEmail(e.target.value)} />
        <input aria-label="NCBI API key for this run" type="password" autoComplete="off" className={inputClass}
          placeholder="NCBI API key (optional)" value={ncbiKey}
          onChange={(e) => setNcbiKey(e.target.value)} />
      </div>
      <ErrorText>{error}</ErrorText>
      <Button size="sm" onClick={resume} loading={busy}>
        Resume run
      </Button>
    </Card>
  )
}

/** One research run: live progress, downloads, validation tools. */
export default function ResearchRunView({ runId, onDeleted }) {
  const { run, setRun, error, loading, reload } = useRun(runId)
  const [actionError, setActionError] = useState(null)
  const [confirm, confirmDialog] = useConfirm()
  const [busy, setBusy] = useState(null)

  if (!run) {
    return (
      <div className="p-4 text-sm" style={{ color: 'var(--color-text-secondary)' }}>
        {error ? <ErrorText>{error}</ErrorText> : loading ? 'Loading…' : null}
      </div>
    )
  }

  const active = isActive(run)
  const progress = run.progress || {}
  const total = progress.total ?? run.total_papers ?? 0
  const hasReferences = (run.files || []).some((file) => file.name === 'references.jsonl')
  const hasKey = (run.files || []).some((file) => file.name === 'validation_key.json')
  const stopped = ['cancelled', 'interrupted', 'failed', 'completed'].includes(run.status)

  const act = async (name, fn) => {
    setBusy(name)
    setActionError(null)
    try {
      await fn()
    } catch (e) {
      setActionError(apiError(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-4" data-testid="research-run-view">
      {confirmDialog}
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-base font-medium" style={{ color: 'var(--color-text-primary)' }}>
            {run.label || 'Research run'}
          </h3>
          <div className="flex items-center gap-2 text-xs mt-1" style={{ color: 'var(--color-text-muted)' }}>
            <StatusBadge status={run.status} />
            <span>Started {formatTimestamp(run.created_at)}</span>
            {run.options?.no_llm && <span>· deterministic (no LLM)</span>}
          </div>
        </div>
        <div className="flex gap-2">
          {active && (
            <Button variant="status-warning" size="sm" loading={busy === 'cancel'}
              onClick={() => act('cancel', async () => { await cancelResearchRun(run.run_id); await reload() })}>
              Stop
            </Button>
          )}
          {!active && (
            <Button variant="ghost" size="sm" loading={busy === 'delete'}
              onClick={async () => {
                if (!await confirm({ title: 'Delete this run?', description: "Its files are deleted too. This can't be undone.", actionLabel: 'Delete run', destructive: true })) return
                act('delete', async () => { await deleteResearchRun(run.run_id); onDeleted?.(run.run_id) })
              }}>
              Delete
            </Button>
          )}
        </div>
      </div>

      {(active || !!progress.total) && (
        <Card>
          {active && progress.phase === 'retry_indeterminate' ? (
            <>
              <ProgressBar completed={progress.retry_done || 0} total={progress.retry_total || 0}
                label="Re-checking references a source could not answer for" />
              <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                {formatCount(progress.retry_recovered)} now answered · paper{' '}
                {formatCount(progress.retry_papers_done)} of {formatCount(progress.retry_papers_total)}
                {progress.eta_seconds ? ` · about ${formatDuration(progress.eta_seconds)} left` : ''}
              </div>
            </>
          ) : (
            <>
              <ProgressBar completed={progress.completed || 0} total={total} label={active ? 'Papers checked' : 'Papers'} />
              <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                {formatCount(progress.references)}
                {/* Lists of papers that were not started are not known yet. */}
                {active && progress.references_known != null && ` of ${formatCount(progress.references_known)} known`}{' '}
                references · {formatCount(progress.failed)} failed ·{' '}
                {formatCount(progress.no_references)} without references
                {progress.rate_limited ? ` · ${formatCount(progress.rate_limited)} requests rate-limited` : ''}
                {active && progress.eta_seconds ? ` · about ${formatDuration(progress.eta_seconds)} left` : ''}
              </div>
            </>
          )}
        </Card>
      )}

      <ErrorText>{run.error || actionError}</ErrorText>
      {run.status === 'cancelled' && (
        <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          Stopped. The files hold every paper finished so far; references checked in unfinished papers are kept
          for when you resume.
        </p>
      )}

      <FlagNote note={run.note} />

      {run.findings_hidden ? (
        <Card>
          <SectionTitle>Findings are hidden</SectionTitle>
          <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            This run shows progress only. The files below contain every finding, and so does the validation key.
          </p>
          {!active && (
            <Button variant="outline" size="sm" loading={busy === 'findings'}
              onClick={() => act('findings', async () => {
                const res = await getResearchRun(run.run_id, true)
                setRun(res.data)
              })}>
              Show findings
            </Button>
          )}
        </Card>
      ) : (
        <OverallSummary summary={run.summary} />
      )}

      {(run.files || []).length > 0 && (
        <Card>
          <SectionTitle>Downloads</SectionTitle>
          <FileDownloads runId={run.run_id} files={run.files} labels={FILE_LABELS} />
        </Card>
      )}

      {stopped && <ResumeControls run={run} onResumed={setRun} />}

      {!active && hasReferences && (
        <>
          <MakeValidationSheet run={run} onDone={setRun} />
          <ScoreRaterSheets runId={run.run_id} hasKey={hasKey} showResult={false} onScored={() => reload()} />
          {run.validation_result && (
            <Card>
              <SectionTitle>Last validation score</SectionTitle>
              <ValidationScore result={run.validation_result} />
            </Card>
          )}
        </>
      )}

      {Array.isArray(run.command_line) && run.command_line.length > 0 && (
        <details className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          <summary className="cursor-pointer">Equivalent CLI command</summary>
          <code className="block mt-1 p-2 rounded break-all" style={{ backgroundColor: 'var(--color-bg-tertiary)' }}>
            academic-refchecker {run.command_line.join(' ')}
          </code>
        </details>
      )}
    </div>
  )
}
