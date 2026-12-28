import { useRef, useState } from 'react'
import Button from '../common/Button'
import { Card, ErrorText, Field, SectionTitle } from '../Research/ui'
import { inputClass, inputStyle } from '../Research/requests'
import { apiError } from '../Research/format'
import { proposeSchema } from '../../utils/api'
import { compactFields, collectLlmRequestFields } from '../../utils/llmRequestFields'
import { downloadBlob } from '../../utils/download'
import { StatusText } from './CellStatus'
import { useMoveMotion } from './useMoveMotion'
import { FIELD_TYPES, buildSchema, columnName, fieldsFromSchema, newField } from './model'

const small = { ...inputStyle, minHeight: 34 }

function FieldRow({ item, index, count, errors, keyError, onChange, onMove, onRemove }) {
  const id = (name) => `field-${item.id}-${name}`
  const errorOf = (name) => errors.filter((e) => e.fieldId === item.id && (e.input === name || (name === 'name' && !e.input)))
  const describe = (name) => (errorOf(name).length ? `${id(name)}-error` : undefined)
  const change = (values) => onChange({ ...item, ...values, origin: 'user' })
  const numeric = ['number', 'integer'].includes(item.type)
  const listed = ['category', 'boolean'].includes(item.type)
  const input = (name, label, props = {}) => (
    <div className="min-w-0">
      <label htmlFor={id(name)} className="block text-xs mb-1" style={{ color: 'var(--color-text-secondary)' }}>{label}</label>
      <input id={id(name)} className={inputClass} style={small} value={item[name]} aria-invalid={!!errorOf(name).length}
        aria-describedby={describe(name)} onChange={(e) => change({ [name]: e.target.value })} {...props} />
      {errorOf(name).map((e) => (
        <p key={e.message} id={`${id(name)}-error`} role="alert" className="text-xs mt-1" style={{ color: 'var(--color-text-primary)' }}>{e.message}</p>
      ))}
    </div>
  )
  const allowedErrors = errorOf('allowed_values')

  return (
    <li data-move-id={item.id} className="relative rounded-lg p-3 space-y-2" style={{ backgroundColor: 'var(--color-bg-primary)', border: '1px solid var(--color-border)' }}
      onKeyDown={(e) => {
        if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); onMove(e.key === 'ArrowUp' ? -1 : 1) }
      }}>
      <div className="grid gap-2" style={{ gridTemplateColumns: 'minmax(140px, 1.4fr) 110px 110px auto' }}>
        {input('name', `Field ${index + 1}: name`, { onBlur: () => item.name !== columnName(item.name) && change({ name: columnName(item.name) }) })}
        <div>
          <label htmlFor={id('type')} className="block text-xs mb-1" style={{ color: 'var(--color-text-secondary)' }}>Type</label>
          <select id={id('type')} className={inputClass} style={small} value={item.type} onChange={(e) => change({ type: e.target.value })}>
            {FIELD_TYPES.map((type) => <option key={type.value} value={type.value}>{type.label}</option>)}
          </select>
        </div>
        {input('unit', 'Unit', { disabled: !numeric, placeholder: numeric ? 'none' : '' })}
        <div className="flex items-end gap-1">
          <Button type="button" variant="ghost" size="sm" disabled={index === 0} aria-label={`Move field ${index + 1} up`} onClick={() => onMove(-1)}>Up</Button>
          <Button type="button" variant="ghost" size="sm" disabled={index === count - 1} aria-label={`Move field ${index + 1} down`} onClick={() => onMove(1)}>Down</Button>
          <Button type="button" variant="ghost" size="sm" aria-label={`Delete field ${index + 1}`} onClick={onRemove}>Delete</Button>
        </div>
      </div>
      {input('description', 'Description', { placeholder: 'What to record, in one sentence' })}
      {listed && (
        <div>
          <label htmlFor={id('allowed')} className="block text-xs mb-1" style={{ color: 'var(--color-text-secondary)' }}>
            {item.type === 'category' ? 'Allowed values, separated by ;' : 'Words that mean yes or no (optional)'}
          </label>
          <input id={id('allowed')} className={inputClass} style={small} value={item.allowedText} aria-invalid={!!allowedErrors.length}
            aria-describedby={`${id('allowed')}-hint`} onChange={(e) => change({ allowedText: e.target.value })}
            placeholder={item.type === 'category' ? 'randomised = randomized, RCT; observational' : 'yes = treated; no = untreated'} />
          <p id={`${id('allowed')}-hint`} className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>
            After = list other wordings. A value counts as found only when it, or one of its wordings, is in the quoted text.
          </p>
          {allowedErrors.map((e) => <p key={e.message} role="alert" className="text-xs" style={{ color: 'var(--color-text-primary)' }}>{e.message}</p>)}
        </div>
      )}
      <div className="flex items-center gap-3 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={item.is_key} aria-describedby={keyError ? 'schema-key-error' : undefined} onChange={(e) => change({ is_key: e.target.checked })} /> Identifies the row
        </label>
        {item.origin === 'proposed' && (
          <>
            <StatusText>Proposed</StatusText>
            <Button type="button" variant="ghost" size="sm" onClick={() => change({})}>Keep</Button>
          </>
        )}
      </div>
    </li>
  )
}

/** Step 1: what one row is, and the fields. The model may propose; the user decides. */
export default function SchemaEditor({ table, setTable, errors, setErrors }) {
  const [request, setRequest] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const fileInput = useRef(null)
  const [fieldList, captureOrder] = useMoveMotion()
  const { fields } = table
  const setFields = (next) => setTable({ ...table, fields: next })

  // A message goes away when the input it is about changes. A name can clash
  // with another field, so a new name also clears the other name messages.
  const changeField = (index, next) => {
    const old = fields[index]
    const changed = new Set(Object.keys(next).filter((key) => next[key] !== old[key]).map((key) => ({ allowedText: 'allowed_values' }[key] || key)))
    if (changed.has('type')) ['unit', 'allowed_values'].forEach((name) => changed.add(name))
    setErrors(errors.filter((e) => (e.fieldId === old.id ? !changed.has(e.input) && !(changed.has('name') && !e.input)
      : !(changed.has(e.input) && ['is_key', 'name'].includes(e.input)))))
    setFields(fields.map((f, i) => (i === index ? next : f)))
  }
  const addField = () => {
    const added = newField()
    setFields([...fields, added])
    requestAnimationFrame(() => document.getElementById(`field-${added.id}-name`)?.focus())
  }
  const removeField = (index) => {
    const next = fields[index + 1] || fields[index - 1]
    setErrors(errors.filter((e) => e.fieldId !== fields[index].id))
    setFields(fields.filter((_, i) => i !== index))
    requestAnimationFrame(() => document.getElementById(next ? `field-${next.id}-name` : 'schema-add-field')?.focus())
  }

  const adopt = (schema, origin) => {
    setErrors([])
    const typed = fields.filter((item) => item.name || item.description)
    const taken = new Set(typed.map((item) => item.name))
    const added = fieldsFromSchema(schema).filter((item) => !taken.has(item.name)).map((item) => ({ ...item, origin }))
    setTable({ ...table, title: table.title || schema.title || '', rowDefinition: table.rowDefinition || schema.row_definition || '',
      notes: table.notes || schema.notes || '', fields: [...typed, ...added] })
  }

  const propose = async () => {
    setBusy(true)
    setError(null)
    try {
      const { fields: llm } = collectLlmRequestFields()
      const res = await proposeSchema(compactFields({ request, llm_config_id: llm.llm_config_id, llm_provider: llm.llm_provider,
        llm_model: llm.llm_model, api_key: llm.api_key }))
      adopt(res.data.schema, 'proposed')
    } catch (e) {
      setError(`${apiError(e)} You can also add fields yourself.`)
    } finally {
      setBusy(false)
    }
  }

  const importFile = async (file) => {
    setError(null)
    try {
      adopt(JSON.parse(await file.text()), 'user')
    } catch {
      setError(`${file.name} is not a fields file.`)
    }
  }
  const save = () => downloadBlob(
    new Blob([JSON.stringify(buildSchema(table, true), null, 2)], { type: 'application/json' }), `${columnName(table.title) || 'schema'}.json`)
  const move = (index, step) => {
    const target = index + step
    if (target < 0 || target >= fields.length) return
    captureOrder()
    const next = [...fields]
    ;[next[index], next[target]] = [next[target], next[index]]
    setFields(next)
  }
  const general = errors.filter((e) => e.field === null || e.field === undefined)
  const rowErrors = general.filter((e) => e.input === 'row_definition')
  const keyErrors = general.filter((e) => e.input === 'is_key')

  return (
    <div className="space-y-4">
      <Card>
        <Field label="Describe the table (optional)" htmlFor="schema-request">
          <textarea id="schema-request" rows={3} className={inputClass} style={inputStyle} value={request} maxLength={4000}
            aria-describedby="schema-request-hint" onChange={(e) => setRequest(e.target.value)} />
        </Field>
        <p id="schema-request-hint" className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          Say what each row is and what to record. A language model proposes fields; you edit them before anything is extracted.
        </p>
        <Button type="button" variant="outline" loading={busy} disabled={!request.trim()} onClick={propose}>Propose fields</Button>
        <ErrorText>{error}</ErrorText>
      </Card>
      <Card>
        <div className="grid gap-3 md:grid-cols-2">
          <Field label="Name of the dataset" htmlFor="schema-title">
            <input id="schema-title" className={inputClass} style={inputStyle} value={table.title} onChange={(e) => setTable({ ...table, title: e.target.value })} />
          </Field>
          <Field label="One row per" htmlFor="schema-row">
            <input id="schema-row" className={inputClass} style={inputStyle} value={table.rowDefinition} placeholder="treatment arm"
              aria-invalid={!!rowErrors.length} aria-describedby={rowErrors.length ? 'schema-row-error' : undefined}
              onChange={(e) => {
                setErrors(errors.filter((item) => item.input !== 'row_definition' && item.input !== 'is_key'))
                setTable({ ...table, rowDefinition: e.target.value })
              }} />
            {rowErrors.map((e) => <div key={e.message} id="schema-row-error"><ErrorText>{e.message}</ErrorText></div>)}
          </Field>
        </div>
        {general.filter((e) => !rowErrors.includes(e) && !keyErrors.includes(e)).map((e) => (
          <div key={e.message} data-general-error tabIndex={-1} className="focus:outline-none"><ErrorText>{e.message}</ErrorText></div>
        ))}
        <SectionTitle action={(
          <span className="flex gap-1">
            <Button type="button" variant="ghost" size="sm" onClick={() => fileInput.current?.click()}>Import fields</Button>
            <Button type="button" variant="ghost" size="sm" disabled={!fields.some((f) => f.name)} onClick={save}>Save fields</Button>
          </span>
        )}>Fields</SectionTitle>
        <input ref={fileInput} type="file" hidden accept=".json" aria-label="Import fields"
          onChange={(e) => { if (e.target.files?.[0]) importFile(e.target.files[0]); e.target.value = '' }} />
        {keyErrors.map((e) => (
          <div key={e.message} id="schema-key-error" data-general-error tabIndex={-1} className="focus:outline-none"><ErrorText>{e.message}</ErrorText></div>
        ))}
        <ol ref={fieldList} className="space-y-3">
          {fields.map((item, index) => (
            <FieldRow key={item.id} item={item} index={index} count={fields.length} errors={errors} keyError={keyErrors.length > 0}
              onChange={(next) => changeField(index, next)} onMove={(step) => move(index, step)} onRemove={() => removeField(index)} />
          ))}
        </ol>
        <Button id="schema-add-field" type="button" variant="outline" size="sm" onClick={addField}>Add field</Button>
      </Card>
    </div>
  )
}
