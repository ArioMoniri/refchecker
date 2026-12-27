import { useRef, useState } from 'react'
import Button from '../common/Button'
import { cancelResearchRun, deleteResearchRun, startBenchmark, uploadBenchmark } from '../../utils/api'
import { collectLlmRequestFields } from '../../utils/llmRequestFields'
import { useRun } from './useRun'
import BenchmarkResults from './BenchmarkResults'
import { apiError, formatCount, formatTimestamp, isActive } from './format'
import {
  Card,
  Checkbox,
  ErrorText,
  Field,
  FileDownloads,
  ProgressBar,
  SectionTitle,
  StatusBadge,
} from './ui'
import { buildBenchmarkPayload, inputClass } from './requests'
import { useConfirm } from '../common/useConfirm'

const BENCHMARK_TYPES = ['.csv', '.jsonl', '.ndjson', '.json']

/** Upload a labelled file; the server answers with the detected columns. */
export function BenchmarkUpload({ onCreated }) {
  const [file, setFile] = useState(null)
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const input = useRef(null)

  const choose = (event) => {
    const chosen = event.target.files?.[0]
    event.target.value = ''
    if (!chosen) return
    if (!BENCHMARK_TYPES.some((ext) => chosen.name.toLowerCase().endsWith(ext))) {
      setError('Upload a .csv, .jsonl or .json file')
      return
    }
    setError(null)
    setFile(chosen)
  }

  const upload = async () => {
    if (!file) return
    setBusy(true)
    setError(null)
    try {
      const formData = new FormData()
      formData.append('file', file)
      if (label.trim()) formData.append('label', label.trim())
      const res = await uploadBenchmark(formData)
      onCreated?.(res.data)
    } catch (e) {
      setError(apiError(e, 'Could not read the benchmark file'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <SectionTitle>New benchmark</SectionTitle>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        A labelled set of references (CSV, JSONL or JSON) where each row says whether the reference is fabricated.
        Same as <code>academic-refchecker --benchmark FILE</code>.
      </p>
      <input ref={input} type="file" accept={BENCHMARK_TYPES.join(',')} className="hidden" onChange={choose}
        data-testid="benchmark-file-input" />
      <div className="flex items-center gap-2">
        <Button variant="outline" size="sm" onClick={() => input.current?.click()} disabled={busy}>
          {file ? 'Choose another file' : 'Choose file'}
        </Button>
        {file && (
          <span className="text-sm" style={{ color: 'var(--color-text-primary)' }}>
            {file.name}
          </span>
        )}
      </div>
      <Field label="Name (optional)" htmlFor="benchmark-label">
        <input id="benchmark-label" className={inputClass} value={label}
          onChange={(e) => setLabel(e.target.value)} />
      </Field>
      <ErrorText>{error}</ErrorText>
      <Button size="sm" onClick={upload} loading={busy} disabled={!file}>
        Upload and detect columns
      </Button>
    </Card>
  )
}

function initialSettings(run) {
  const inspection = run?.inspection || {}
  const options = run?.options || {}
  return {
    // An empty column means auto-detect, which picks the detected column.
    labelColumn: options.label_column || inspection.label_column || '',
    textColumn: options.text_column || inspection.text_column || '',
    groupColumn: options.group_column || '',
    fabricated: options.fabricated_values || inspection.detected_fabricated_values || [],
    fabricatedText: (options.fabricated_values || []).join(', '),
    sample: options.sample ?? '',
    seed: options.seed ?? 0,
    maxFailedSources: options.max_failed_sources ?? 0,
    noLlm: !!options.no_llm,
  }
}

function ColumnSelect({ id, label, value, onChange, columns, allowNone, hint }) {
  return (
    <Field label={label} htmlFor={id} hint={hint}>
      <select id={id} className={inputClass} value={value} onChange={(e) => onChange(e.target.value)}>
        {allowNone && <option value="">{allowNone}</option>}
        {columns.map((column) => (
          <option key={column} value={column}>
            {column}
          </option>
        ))}
      </select>
    </Field>
  )
}

function BenchmarkSettings({ run, disabled, onStarted }) {
  const inspection = run.inspection || {}
  const columns = inspection.columns || []
  const [settings, setSettings] = useState(() => initialSettings(run))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  const set = (name) => (value) => setSettings((prev) => ({ ...prev, [name]: value }))
  const usesDetectedLabel = settings.labelColumn === (inspection.label_column || '')
  const toggleValue = (value, checked) =>
    setSettings((prev) => ({
      ...prev,
      fabricated: checked ? [...prev.fabricated, value] : prev.fabricated.filter((v) => v !== value),
    }))

  const start = async () => {
    if (settings.sample !== '' && !(Number(settings.sample) > 0)) return setError('Sample size must be a positive number')
    setBusy(true)
    setError(null)
    try {
      const payload = buildBenchmarkPayload(settings, inspection, collectLlmRequestFields().fields)
      const res = await startBenchmark(run.run_id, payload)
      onStarted?.(res.data)
    } catch (e) {
      setError(apiError(e, 'Could not start the benchmark'))
    } finally {
      setBusy(false)
    }
  }

  const startLabel = run.status === 'draft' ? 'Run benchmark'
    : run.status === 'completed' ? 'Run again (re-scores, keeps finished references)'
      : 'Resume benchmark'

  return (
    <Card>
      <SectionTitle>Settings</SectionTitle>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        {formatCount(inspection.rows)} rows · {columns.length} columns detected
        {inspection.has_structured_title ? ' · structured titles found' : ''}
      </p>
      <div className="grid gap-3 sm:grid-cols-3">
        <ColumnSelect id="benchmark-label-column" label="Label column" value={settings.labelColumn}
          onChange={set('labelColumn')} columns={columns} allowNone="(auto-detect)" />
        <ColumnSelect id="benchmark-text-column" label="Citation text column" value={settings.textColumn}
          onChange={set('textColumn')} columns={columns} allowNone="(auto-detect)"
          hint="Used when a row has no structured title." />
        <ColumnSelect id="benchmark-group-column" label="Group column (optional)" value={settings.groupColumn}
          onChange={set('groupColumn')} columns={columns} allowNone="(none)" hint="e.g. hallucination_type" />
      </div>

      <Field label="Values that mean fabricated">
        {usesDetectedLabel && (inspection.label_values || []).length > 0 ? (
          <div className="flex flex-wrap gap-x-4 gap-y-1" data-testid="benchmark-label-values">
            {inspection.label_values.map(({ value, count }) => (
              <Checkbox key={value} id={`benchmark-fab-${value}`} label={`${value || '(empty)'} (${count})`}
                checked={settings.fabricated.includes(value)} onChange={(checked) => toggleValue(value, checked)} />
            ))}
          </div>
        ) : (
          <input aria-label="Fabricated values" className={inputClass}
            value={settings.fabricatedText} onChange={(e) => set('fabricatedText')(e.target.value)}
            placeholder={(inspection.default_fabricated_values || []).join(', ')} />
        )}
        <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
          Nothing selected: the defaults ({(inspection.default_fabricated_values || []).slice(0, 6).join(', ')}…).
        </p>
      </Field>

      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Sample size" htmlFor="benchmark-sample" hint="Stratified by label and group. Empty: all.">
          <input id="benchmark-sample" type="number" min={1} className={inputClass}
            value={settings.sample} onChange={(e) => set('sample')(e.target.value)} placeholder="all" />
        </Field>
        <Field label="Seed" htmlFor="benchmark-seed">
          <input id="benchmark-seed" type="number" className={inputClass}
            value={settings.seed} onChange={(e) => set('seed')(e.target.value)} />
        </Field>
        <Field label="Max failed sources" htmlFor="benchmark-max-failed"
          hint="Trust 'not found' when at most N sources failed; otherwise indeterminate.">
          <input id="benchmark-max-failed" type="number" min={0} className={inputClass}
            value={settings.maxFailedSources} onChange={(e) => set('maxFailedSources')(e.target.value)} />
        </Field>
      </div>
      <Checkbox id="benchmark-no-llm" label="Deterministic mode (no LLM)" checked={settings.noLlm}
        onChange={set('noLlm')} hint="Otherwise the LLM selected in the sidebar is used, with your own keys." />
      <ErrorText>{error}</ErrorText>
      <Button size="sm" onClick={start} loading={busy} disabled={disabled}>
        {startLabel}
      </Button>
    </Card>
  )
}

/** One benchmark: settings, live progress with Stop, results and downloads. */
export default function BenchmarkView({ runId, onDeleted }) {
  const { run, setRun, error, reload } = useRun(runId)
  const [actionError, setActionError] = useState(null)
  const [confirm, confirmDialog] = useConfirm()
  const [busy, setBusy] = useState(null)

  if (!run) return <div className="p-4"><ErrorText>{error}</ErrorText></div>

  const active = isActive(run)
  const progress = run.progress || {}
  const total = progress.total ?? run.total_items ?? 0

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
    <div className="space-y-4" data-testid="benchmark-view">
      {confirmDialog}
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-base font-semibold" style={{ color: 'var(--color-text-primary)' }}>
            {run.label || 'Benchmark'}
          </h3>
          <div className="flex items-center gap-2 text-xs mt-1" style={{ color: 'var(--color-text-muted)' }}>
            <StatusBadge status={run.status} />
            <span>Uploaded {formatTimestamp(run.created_at)}</span>
          </div>
        </div>
        <div className="flex gap-2">
          {active ? (
            <Button variant="status-warning" size="sm" loading={busy === 'cancel'}
              onClick={() => act('cancel', async () => { await cancelResearchRun(run.run_id); await reload() })}>
              Stop
            </Button>
          ) : (
            <Button variant="ghost" size="sm" loading={busy === 'delete'}
              onClick={async () => {
                if (!await confirm({ title: 'Delete this benchmark?', description: "Its results are deleted too. This can't be undone.", actionLabel: 'Delete benchmark', destructive: true })) return
                act('delete', async () => { await deleteResearchRun(run.run_id); onDeleted?.(run.run_id) })
              }}>
              Delete
            </Button>
          )}
        </div>
      </div>

      {active && (
        <Card>
          <ProgressBar completed={progress.completed || 0} total={total} label="References checked" />
        </Card>
      )}
      <ErrorText>{run.error || actionError}</ErrorText>

      {/* Keyed by run, so a different run starts from its own settings (no reset effect to race user edits). */}
      {!active && <BenchmarkSettings key={run.run_id} run={run} onStarted={setRun} />}

      {(run.files || []).length > 0 && (
        <Card>
          <SectionTitle>Downloads</SectionTitle>
          <FileDownloads runId={run.run_id} files={run.files} />
        </Card>
      )}

      <BenchmarkResults summary={run.summary} />
    </div>
  )
}
