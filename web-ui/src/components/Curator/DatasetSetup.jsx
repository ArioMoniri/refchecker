import { useRef, useState } from 'react'
import Button from '../common/Button'
import { Card, Checkbox, ErrorText, Field } from '../Research/ui'
import { inputClass, inputStyle } from '../Research/requests'
import { apiError } from '../Research/format'
import { startDataset, validateSchema } from '../../utils/api'
import { appendFields, collectLlmRequestFields } from '../../utils/llmRequestFields'
import { useConfigStore } from '../../stores/useConfigStore'
import { useCuratorStore } from '../../stores/useCuratorStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import SchemaEditor from './SchemaEditor'
import PaperPicker, { buildPaperList } from './PaperPicker'
import { buildSchema, fieldsFromSchema, newField, plural } from './model'

const STEPS = ['Fields', 'Papers', 'Extract']
// The same limits as --curate-max-tokens, -max-usd, -max-calls and -part-chars.
const LIMITS = [
  ['max_tokens_per_run', 'Stop after this many tokens', { min: 1, step: 1 }],
  ['max_usd_per_run', 'Stop at this cost in USD (needs a model with a known price)', { min: 0.01, step: 0.01 }],
  ['max_calls_per_paper', 'Model calls per paper (default 20)', { min: 1, step: 1 }],
  ['max_input_chars', 'Characters sent at once (default 120,000)', { min: 8000, step: 1000 }],
]

export default function DatasetSetup() {
  const { draft, openDataset, clearDraft } = useCuratorStore()
  // Subscribe, so a model chosen in Settings meanwhile shows up here.
  useConfigStore()
  const [step, setStep] = useState(0)
  const [table, setTable] = useState(() => ({
    title: draft?.title || '', rowDefinition: draft?.schema?.row_definition || '', notes: draft?.schema?.notes || '',
    fields: draft?.schema ? fieldsFromSchema(draft.schema) : [newField()],
  }))
  const [papers, setPapers] = useState(draft?.papers || [])
  const [uploads, setUploads] = useState([])
  const [supplements, setSupplements] = useState(true)
  const [email, setEmail] = useState('')
  const [limits, setLimits] = useState({ max_tokens_per_run: '', max_usd_per_run: '', max_calls_per_paper: '', max_input_chars: '' })
  const [errors, setErrors] = useState([])
  const [unknownUnits, setUnknownUnits] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const body = useRef(null)
  const { config } = collectLlmRequestFields()
  const { list, files } = buildPaperList(papers, uploads)
  const proposed = table.fields.filter((item) => item.origin === 'proposed').length

  const next = async () => {
    setError(null)
    if (step === 1) { setStep(2); return }
    setBusy(true)
    try {
      const { data } = await validateSchema(buildSchema(table, true))
      setErrors(data.errors)
      setUnknownUnits(data.unknown_units)
      if (data.valid) {
        // Going on is the user's acceptance of the fields, proposed ones included.
        setTable({ ...table, fields: table.fields.map((item) => ({ ...item, origin: 'user' })) })
        setStep(1)
      } else {
        requestAnimationFrame(() => body.current?.querySelector('[aria-invalid="true"]')?.focus())
      }
    } catch (e) {
      setError(apiError(e))
    } finally {
      setBusy(false)
    }
  }

  const start = async () => {
    setBusy(true)
    setError(null)
    try {
      const { fields: llm } = collectLlmRequestFields()
      const form = appendFields(new FormData(), {
        table: JSON.stringify(buildSchema(table, true)), papers: JSON.stringify(list), title: table.title, supplements,
        contact_email: email.trim(), ...limits,
        llm_config_id: llm.llm_config_id, llm_provider: llm.llm_provider, llm_model: llm.llm_model, api_key: llm.api_key,
      })
      files.forEach((file) => form.append('files', file))
      const res = await startDataset(form)
      openDataset(res.data.run_id)
    } catch (e) {
      setError(`Extraction did not start: ${apiError(e)}`)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="h-full flex flex-col">
      <div className="flex-1 overflow-y-auto" ref={body}>
        <div className="mx-auto p-6 space-y-4" style={{ maxWidth: 880 }}>
          <ol className="flex gap-6 text-sm" aria-label="Steps">
            {STEPS.map((name, index) => (
              <li key={name} aria-current={index === step ? 'step' : undefined}
                style={{ color: index === step ? 'var(--color-text-primary)' : 'var(--color-text-secondary)', fontWeight: index === step ? 600 : 400 }}>
                {index + 1}. {name}
              </li>
            ))}
          </ol>
          {step === 0 && <SchemaEditor table={table} setTable={setTable} errors={errors} />}
          {step === 1 && <PaperPicker papers={papers} setPapers={setPapers} uploads={uploads} setUploads={setUploads} />}
          {step === 2 && (
            <Card>
              <dl className="grid gap-2 text-sm" style={{ gridTemplateColumns: '140px 1fr' }}>
                <dt style={{ color: 'var(--color-text-secondary)' }}>One row per</dt><dd>{table.rowDefinition}</dd>
                <dt style={{ color: 'var(--color-text-secondary)' }}>Fields</dt><dd>{table.fields.map((item) => `${item.name}${item.unit ? ` (${item.unit})` : ''}`).join(', ')}</dd>
                <dt style={{ color: 'var(--color-text-secondary)' }}>Papers</dt><dd>{plural(list.length, 'paper')}, {plural(files.length, 'file')} of your own</dd>
                <dt style={{ color: 'var(--color-text-secondary)' }}>Model</dt><dd>{config ? `${config.provider}, ${config.model || 'default model'}` : 'None chosen'}</dd>
              </dl>
              {unknownUnits.map((unit) => (
                <p key={unit} className="text-sm">&quot;{unit}&quot; is not a unit this tool can convert. Values will be kept only when the paper uses the same unit.</p>
              ))}
              <Checkbox id="dataset-supplements" checked={supplements} onChange={setSupplements} label="Include supplementary files" />
              <div className="grid gap-3 md:grid-cols-2">
                <Field label="Contact e-mail for Unpaywall (optional, not stored)" htmlFor="dataset-email">
                  <input id="dataset-email" type="email" autoComplete="email" className={inputClass} style={inputStyle} value={email} onChange={(e) => setEmail(e.target.value)} />
                </Field>
              </div>
              <details>
                <summary className="text-sm cursor-pointer">Limits</summary>
                <div className="grid gap-3 md:grid-cols-2 pt-3">
                  {LIMITS.map(([name, label, attributes]) => (
                    <Field key={name} label={label} htmlFor={`limit-${name}`}>
                      <input id={`limit-${name}`} type="number" className={inputClass} style={inputStyle} value={limits[name]} {...attributes}
                        onChange={(e) => setLimits({ ...limits, [name]: e.target.value })} />
                    </Field>
                  ))}
                </div>
              </details>
              {config ? (
                <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
                  Text from these papers is sent to {config.provider}, {config.model || 'its default model'}. Usage is recorded as the run goes; no estimate is available beforehand.
                </p>
              ) : (
                <p className="text-sm">
                  Extraction needs a language model. Choose one in Settings.{' '}
                  <Button type="button" variant="outline" size="sm" onClick={() => useSettingsStore.getState().openSettings('LLM')}>Open settings</Button>
                </p>
              )}
            </Card>
          )}
          <ErrorText>{error}</ErrorText>
        </div>
      </div>
      {/* Room on the right for the floating debug button. */}
      <div className="flex justify-between pl-6 py-3 border-t" style={{ paddingRight: 80, borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-secondary)' }}>
        <Button type="button" variant="ghost" onClick={() => (step ? setStep(step - 1) : clearDraft())}>{step ? 'Back' : 'Cancel'}</Button>
        {step < 2 ? (
          <Button type="button" loading={busy} disabled={step === 1 && !list.length} onClick={next}>
            {step === 0 && proposed ? 'Keep proposed fields and continue' : 'Next'}
          </Button>
        ) : (
          <Button type="button" loading={busy} disabled={!config || !list.length} onClick={start}>Extract from {plural(list.length, 'paper')}</Button>
        )}
      </div>
    </div>
  )
}
