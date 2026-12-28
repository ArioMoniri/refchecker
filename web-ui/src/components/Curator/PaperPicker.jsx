import { useState } from 'react'
import Button from '../common/Button'
import { Card, ErrorText, Field } from '../Research/ui'
import { inputClass, inputStyle } from '../Research/requests'
import { formatBytes } from '../Research/format'
import FilePicker from './FilePicker'
import { parseIdentifiers, plural, sortFiles } from './model'

/** Step 2: identifiers and files. A file is its own paper until it is attached to another one. */
export default function PaperPicker({ draft, update }) {
  const { papers, uploads, identifiers: text } = draft
  const setUploads = (next) => update({ uploads: next })
  const setText = (next) => update({ identifiers: next })
  const [notes, setNotes] = useState([])

  const addIdentifiers = () => {
    const { unique, duplicates } = parseIdentifiers(text)
    const known = new Set(papers.map((paper) => paper.spec.toLowerCase()))
    const fresh = unique.filter((spec) => !known.has(spec.toLowerCase()))
    const dropped = duplicates + unique.length - fresh.length
    update({ papers: [...papers, ...fresh.map((spec) => ({ spec }))], identifiers: '' })
    setNotes(dropped ? [`${plural(dropped, 'duplicate')} removed`] : [])
  }
  const addFiles = (files) => {
    const { accepted, rejected } = sortFiles(files, uploads.map((item) => item.file))
    setUploads([...uploads, ...accepted.map((file) => ({ file, belongsTo: '' }))])
    setNotes(rejected)
  }

  const added = new Set(uploads.map((item) => item.file.name))
  const missing = draft.missingFiles.filter((name) => !added.has(name))

  return (
    <Card>
      {missing.length > 0 && (
        <p className="text-sm" role="note">
          {missing.length === 1 ? 'This file was not copied. Add it again: ' : `These ${missing.length} files were not copied. Add them again: `}{missing.join(', ')}.
        </p>
      )}
      <Field label="Identifiers" htmlFor="dataset-identifiers">
        <textarea id="dataset-identifiers" rows={4} className={inputClass} style={inputStyle} value={text}
          aria-describedby="dataset-identifiers-hint" onChange={(e) => setText(e.target.value)} />
      </Field>
      <p id="dataset-identifiers-hint" className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        One per line: DOI, PMID, PMCID, arXiv ID, or title | first author | year.
      </p>
      <div className="flex flex-wrap items-center gap-3">
        <Button type="button" variant="outline" size="sm" disabled={!text.trim()} onClick={addIdentifiers}>Add to list</Button>
        <FilePicker onFiles={addFiles} />
      </div>
      <div role="status">{notes.map((note) => <ErrorText key={note}>{note}</ErrorText>)}</div>
      {papers.length + uploads.length === 0 && <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>No papers added yet.</p>}
      <ul className="text-sm">
        {papers.map((paper, index) => (
          <li key={paper.spec} className="flex items-center gap-3 py-2 border-b" style={{ borderColor: 'var(--color-border)' }}>
            <span className="flex-1 min-w-0">
              {paper.title && <span className="block truncate">{paper.title}</span>}
              <span className={paper.title ? 'text-xs' : ''} style={paper.title ? { color: 'var(--color-text-secondary)' } : undefined}>{paper.spec}</span>
            </span>
            <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${paper.spec}`} onClick={() => {
              update({ papers: papers.filter((_, i) => i !== index),
                uploads: uploads.map((item) => (item.belongsTo === paper.spec ? { ...item, belongsTo: '' } : item)) })
            }}>Remove</Button>
          </li>
        ))}
        {uploads.map((item, index) => {
          const others = uploads.filter((other, i) => i !== index && !other.belongsTo)
          return (
            <li key={`${item.file.name}${item.file.size}`} className="flex flex-wrap items-center gap-3 py-2 border-b" style={{ borderColor: 'var(--color-border)' }}>
              <span className="flex-1 min-w-0 truncate">{item.file.name} <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{formatBytes(item.file.size)}</span></span>
              <label className="flex items-center gap-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                Belongs to
                <select className="px-2 py-1 rounded-lg" style={{ ...inputStyle, maxWidth: 240 }} value={item.belongsTo} aria-label={`Belongs to, ${item.file.name}`}
                  onChange={(e) => setUploads(uploads.map((other, i) => {
                    if (i === index) return { ...other, belongsTo: e.target.value }
                    // A file that others were attached to cannot itself move away under them.
                    return other.belongsTo === item.file.name && e.target.value ? { ...other, belongsTo: '' } : other
                  }))}>
                  <option value="">its own paper</option>
                  {papers.map((paper) => <option key={paper.spec} value={paper.spec}>{paper.title || paper.spec}</option>)}
                  {others.map((other) => <option key={other.file.name} value={other.file.name}>{other.file.name}</option>)}
                </select>
              </label>
              <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${item.file.name}`} onClick={() => setUploads(
                uploads.filter((_, i) => i !== index).map((other) => (other.belongsTo === item.file.name ? { ...other, belongsTo: '' } : other)))}>Remove</Button>
            </li>
          )
        })}
      </ul>
    </Card>
  )
}

/** The paper list and file order the server expects. */
// eslint-disable-next-line react-refresh/only-export-components
export function buildPaperList(papers, uploads) {
  const files = uploads.map((item) => item.file)
  const attached = (name) => uploads.flatMap((item, index) => (item.belongsTo === name ? [index] : []))
  const list = [
    ...papers.map((paper) => ({ spec: paper.spec, files: attached(paper.spec) })),
    ...uploads.flatMap((item, index) => (item.belongsTo ? [] : [{ spec: '', files: [index, ...attached(item.file.name)] }])),
  ]
  return { list, files }
}
