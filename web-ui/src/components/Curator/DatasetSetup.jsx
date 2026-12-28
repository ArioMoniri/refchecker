import { useEffect, useRef, useState } from 'react'
import Button from '../common/Button'
import Modal from '../common/Modal'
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
import { buildSchema, draftIsEmpty, plural } from './model'

const STEPS = ['Fields', 'Papers', 'Extract']
// The same limits as --curate-max-tokens, -max-usd, -max-calls and -part-chars.
const LIMITS = [
  ['max_tokens_per_run', 'Stop after this many tokens', { min: 1, step: 1 }],
  ['max_usd_per_run', 'Stop at this cost in USD (needs a model with a known price)', { min: 0.01, step: 0.01 }],
  ['max_calls_per_paper', 'Model calls per paper (default 20)', { min: 1, step: 1 }],
  ['max_input_chars', 'Characters sent at once (default 120,000)', { min: 8000, step: 1000 }],
]

export default function DatasetSetup() {
  const { draft, updateDraft, openDataset, clearDraft, moveFocus, focusMoved } = useCuratorStore()
  // Subscribe, so a model chosen in Settings meanwhile shows up here.
  useConfigStore()
  const { step, table, papers, uploads, supplements, email, limits } = draft
  const setTable = (next) => updateDraft({ table: next })
  const setStep = (next) => { updateDraft({ step: next }); useCuratorStore.setState({ moveFocus: true }) }
  const [asking, setAsking] = useState(false)
  const [errors, setErrors] = useState([])
  const [unknownUnits, setUnknownUnits] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const body = useRef(null)
  const heading = useRef(null)
  const { config } = collectLlmRequestFields()
  const { list, files } = buildPaperList(papers, uploads)
  const proposed = table.fields.filter((item) => item.origin === 'proposed').length

  // A new step or a new setup starts at its heading, for the keyboard and for screen readers.
  useEffect(() => {
    if (!moveFocus) return
    body.current?.scrollTo?.({ top: 0 })
    heading.current?.focus()
    focusMoved()
  }, [moveFocus, step, focusMoved])

  const next = async () => {
    setError(null)
    if (step === 1) { setStep(2); return }
    setBusy(true)
    try {
      const { data } = await validateSchema(buildSchema(table, true))
      // Tied to the field, not to its position: fields can be moved and deleted.
      setErrors(data.errors.map((e) => ({ ...e, fieldId: table.fields[e.field]?.id })))
      setUnknownUnits(data.unknown_units)
      if (data.valid) {
        // Going on is the user's acceptance of the fields, proposed ones included.
        setTable({ ...table, fields: table.fields.map((item) => ({ ...item, origin: 'user' })) })
        setStep(1)
      } else {
        requestAnimationFrame(() => {
          const target = body.current?.querySelector('[aria-invalid="true"], [data-general-error]')
          target?.focus()
          target?.scrollIntoView?.({ block: 'center' })
        })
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
      clearDraft()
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
          <h2 ref={heading} tabIndex={-1} className="text-base font-semibold focus:outline-none">Step {step + 1}: {STEPS[step]}</h2>
          {step === 0 && <SchemaEditor table={table} setTable={setTable} errors={errors} setErrors={setErrors} />}
          {step === 1 && <PaperPicker draft={draft} update={updateDraft} />}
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
              <Checkbox id="dataset-supplements" checked={supplements} onChange={(value) => updateDraft({ supplements: value })} label="Include supplementary files" />
              <div className="grid gap-3 md:grid-cols-2">
                <Field label="Contact e-mail for Unpaywall (optional, not stored)" htmlFor="dataset-email">
                  <input id="dataset-email" type="email" autoComplete="email" className={inputClass} style={inputStyle} value={email} onChange={(e) => updateDraft({ email: e.target.value })} />
                </Field>
              </div>
              <details>
                <summary className="text-sm cursor-pointer">Limits</summary>
                <div className="grid gap-3 md:grid-cols-2 pt-3">
                  {LIMITS.map(([name, label, attributes]) => (
                    <Field key={name} label={label} htmlFor={`limit-${name}`}>
                      <input id={`limit-${name}`} type="number" className={inputClass} style={inputStyle} value={limits[name]} {...attributes}
                        onChange={(e) => updateDraft({ limits: { ...limits, [name]: e.target.value } })} />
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
        <Button type="button" variant="ghost" onClick={() => { if (step) setStep(step - 1); else if (draftIsEmpty(draft)) clearDraft(); else setAsking(true) }}>{step ? 'Back' : 'Cancel'}</Button>
        {step < 2 ? (
          <Button type="button" loading={busy} disabled={step === 1 && !list.length} onClick={next}>
            {step === 0 && proposed ? 'Keep proposed fields and continue' : 'Next'}
          </Button>
        ) : (
          <Button type="button" loading={busy} disabled={!config || !list.length} onClick={start}>Extract from {plural(list.length, 'paper')}</Button>
        )}
      </div>
      <Modal isOpen={asking} onClose={() => setAsking(false)} title="Discard this setup?">
        <p className="text-sm mb-4">The fields and papers you entered are removed. You can also leave this page and come back to them until you close the app.</p>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => setAsking(false)}>Keep editing</Button>
          <Button type="button" variant="danger" onClick={clearDraft}>Discard</Button>
        </div>
      </Modal>
    </div>
  )
}
