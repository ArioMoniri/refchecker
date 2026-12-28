// Pure helpers for the full-text and dataset views. Statuses, reasons and
// messages come from the server (the shared core), so every path words them
// the same way.

import { STATUS_LABELS, isActive } from '../Research/format'

export const FIELD_TYPES = [
  { value: 'text', label: 'Text' },
  { value: 'number', label: 'Number' },
  { value: 'integer', label: 'Integer' },
  { value: 'category', label: 'Choice' },
  { value: 'boolean', label: 'Yes/No' },
  { value: 'date', label: 'Date' },
]

export const FILTERS = [
  { id: 'all', label: 'All', statuses: null },
  { id: 'verified', label: 'Found in source', statuses: ['verified'] },
  { id: 'unverified', label: 'Not verified', statuses: ['unverified', 'conflict'] },
  { id: 'not_found', label: 'No value', statuses: ['not_found', 'not_processed'] },
]

export const PAPER_STATUS = {
  queued: 'Waiting',
  done: 'Read',
  partly_read: 'Partly read',
  failed: 'Failed',
  no_text: 'No full text',
  cancelled: 'Stopped',
}

/** How a finished dataset run ended; the core decides, so the command line says the same. */
const OUTCOMES = { finished: 'Finished', finished_with_gaps: 'Finished with gaps', no_rows: 'No rows', budget_reached: 'Limit reached' }
export const runLabel = (run, outcome) => (isActive(run) ? STATUS_LABELS[run.status] : OUTCOMES[outcome] || STATUS_LABELS[run.status] || run.status)

export const FULLTEXT_STATUS = {
  found: 'Found',
  not_found: 'No open copy found',
  could_not_check: 'Could not check',
  needs_confirmation: 'Not confirmed',
  identifier_conflict: 'Identifiers disagree',
  invalid_input: 'Not usable',
  cancelled: 'Stopped',
}

export const plural = (n, one, many = `${one}s`) => `${Number(n).toLocaleString()} ${n === 1 ? one : many}`

export const newField = (values = {}) => ({
  id: Math.random().toString(36).slice(2),
  name: '', type: 'text', unit: '', description: '', allowedText: '', is_key: false, origin: 'user', ...values,
})

/** "Dose (mg)" -> "dose_mg", the column name the export uses. */
export function columnName(text) {
  const slug = (text || '').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 64)
  return slug && !/^[a-z]/.test(slug) ? `f_${slug}`.slice(0, 64) : slug
}

/** "randomised = randomized, RCT; observational" -> allowed values with other wordings. */
export function parseAllowed(text) {
  return (text || '').split(';').map((part) => {
    const [value, ...rest] = part.split('=')
    return { value: value.trim(), synonyms: rest.join('=').split(',').map((s) => s.trim()).filter(Boolean) }
  }).filter((item) => item.value)
}

export const formatAllowed = (values) => (values || [])
  .map((item) => (item.synonyms?.length ? `${item.value} = ${item.synonyms.join(', ')}` : item.value)).join('; ')

export const fieldsFromSchema = (schema) => (schema?.fields || []).map((item) => newField({
  name: item.name, type: item.type, unit: item.unit || '', description: item.description || '',
  allowedText: formatAllowed(item.allowed_values), is_key: !!item.is_key, origin: item.origin || 'user',
}))

const EMPTY_LIMITS = { max_tokens_per_run: '', max_usd_per_run: '', max_calls_per_paper: '', max_input_chars: '' }

/** The setup of a new dataset. `missingFiles` names files of a copied dataset that must be added again. */
export const createDraft = ({ title = '', schema, papers = [], missingFiles = [] } = {}) => ({
  step: 0,
  table: { title, rowDefinition: schema?.row_definition || '', notes: schema?.notes || '', fields: schema ? fieldsFromSchema(schema) : [newField()] },
  papers, missingFiles, uploads: [], identifiers: '', supplements: true, email: '', limits: EMPTY_LIMITS,
})

export const draftIsEmpty = ({ table, papers, uploads, identifiers }) => !(
  table.title || table.rowDefinition || papers.length || uploads.length || identifiers.trim()
  || table.fields.some((item) => item.name || item.description))

/** "CC BY 4.0" for a licence address, short names as they are, and '' for a long statement. */
export function licenceName(text) {
  const found = /creativecommons\.org\/(licenses|publicdomain)\/([a-z-]+)(?:\/(\d\.\d))?/i.exec(text || '')
  if (found) return `${found[1].toLowerCase() === 'licenses' ? 'CC ' : ''}${found[2] === 'zero' ? 'CC0' : found[2].toUpperCase()}${found[3] ? ` ${found[3]}` : ''}`
  return (text || '').length <= 30 ? text || '' : ''
}

/** The table definition sent to the server and saved as the CLI's schema file. */
export function buildSchema({ title, rowDefinition, notes, fields }, confirmed) {
  return {
    title: title || '',
    row_definition: rowDefinition || '',
    notes: notes || '',
    confirmed,
    fields: fields.map((item) => ({
      name: item.name,
      type: item.type,
      unit: ['number', 'integer'].includes(item.type) ? item.unit.trim() : '',
      description: item.description.trim(),
      allowed_values: ['category', 'boolean'].includes(item.type) ? parseAllowed(item.allowedText) : [],
      is_key: item.is_key,
      origin: 'user',
    })),
  }
}

export const SUPPORTED_FILES = ['.pdf', '.xml', '.nxml', '.xlsx', '.csv', '.tsv']

/** Split files into usable ones and reasons for the rest; repeats of a file are ignored. */
export function sortFiles(files, existing = []) {
  const seen = new Set(existing.map((f) => `${f.name}:${f.size}`))
  const accepted = []
  const rejected = []
  for (const file of files) {
    const key = `${file.name}:${file.size}`
    const extension = (/\.[^.]+$/.exec(file.name.toLowerCase()) || [''])[0]
    if (!SUPPORTED_FILES.includes(extension)) rejected.push(`${file.name}: ${extension || 'files without an extension'} is not supported.`)
    else if (!seen.has(key)) { seen.add(key); accepted.push(file) }
  }
  return { accepted, rejected }
}

/** Unique identifier lines and how many repeats were dropped. */
export function parseIdentifiers(text) {
  const lines = (text || '').split(/\r?\n/).map((line) => line.trim()).filter((line) => line && !line.startsWith('#'))
  const unique = []
  const seen = new Set()
  for (const line of lines) {
    if (!seen.has(line.toLowerCase())) { seen.add(line.toLowerCase()); unique.push(line) }
  }
  return { unique, duplicates: lines.length - unique.length }
}

/** Works found for a title, without the one that was chosen, so a wrong choice can be replaced. */
export const otherChoices = (paper) => (paper.choices?.length ? paper.choices : paper.candidates || []).filter((item) => item.spec !== paper.spec)

/** Table lines: every row, and one message line for a paper without rows. */
export function tableLines(papers, rowsByPaper, { filter = 'all', paperId = '' } = {}) {
  const statuses = FILTERS.find((item) => item.id === filter)?.statuses
  const lines = []
  for (const paper of papers) {
    if (paperId && paper.paper_id !== paperId) continue
    const rows = rowsByPaper[paper.paper_id] || []
    const shown = statuses ? rows.filter((row) => Object.values(row.cells).some((cell) => statuses.includes(cell.status))) : rows
    shown.forEach((row) => lines.push({ kind: 'row', key: row.row_id, paper, row, number: rows.indexOf(row) + 1 }))
    if (!rows.length && !statuses) lines.push({ kind: 'message', key: paper.paper_id, paper })
  }
  return lines
}

export function countCells(rowsByPaper, paperId = '') {
  const counts = { all: 0, verified: 0, unverified: 0, not_found: 0 }
  for (const [id, rows] of Object.entries(rowsByPaper)) {
    if (paperId && id !== paperId) continue
    for (const row of rows) {
      for (const cell of Object.values(row.cells)) {
        counts.all += 1
        const group = FILTERS.find((item) => item.statuses?.includes(cell.status))
        if (group) counts[group.id] += 1
      }
    }
  }
  return counts
}

export function usageText(usage) {
  if (!usage || !usage.calls) return ''
  const cost = usage.cost_usd === null || usage.cost_usd === undefined
    ? 'Cost not known for this model.'
    : `About $${usage.cost_usd.toFixed(4)}, from listed prices.`
  const missing = usage.calls_without_tokens ? ` ${plural(usage.calls_without_tokens, 'call')} without token counts.` : ''
  return `${usage.input_tokens.toLocaleString()} tokens in, ${usage.output_tokens.toLocaleString()} out. ${cost}${missing}`
}
