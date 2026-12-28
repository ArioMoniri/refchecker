import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import Button from '../common/Button'
import { FindBar, ZoomControls } from '../common/ViewerControls'
import NativePdfViewer from '../MainPanel/NativePdfViewer'
import { ErrorText } from '../Research/ui'
import { apiError } from '../Research/format'
import { getCellEvidence, getDatasetSource } from '../../utils/api'
import CellStatus from './CellStatus'

const ZOOM_MIN = 0.5
const ZOOM_MAX = 3
const clampZoom = (value) => Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, Math.round(value * 100) / 100))
const secondary = { color: 'var(--color-text-secondary)' }

function conversionText(cell) {
  const c = cell.conversion
  if (!c?.from) return ''
  const rule = c.formula || `factor ${c.factor}`
  return `${c.value} ${c.from} converted to ${c.result} ${c.to} by the app (${rule})${c.rounded ? `, rounded from ${c.unrounded}` : ''}.`
}

function locationText(cell, file) {
  return [
    file?.name, cell.page && `PDF page ${cell.page}`, cell.sheet ? `sheet ${cell.sheet}` : cell.section, !cell.sheet && cell.table_label,
    cell.address && `cell ${cell.address}`,
  ].filter(Boolean).join(', ')
}

function Marked({ excerpt }) {
  const { text, start, end, value_start: from, value_end: to } = excerpt
  const inside = from !== null && to !== null
  return (
    <mark style={{ backgroundColor: 'rgba(59,130,246,0.14)', color: 'inherit' }}>
      {inside ? <>{text.slice(start, from)}<strong style={{ outline: '2px solid rgb(37,99,235)', borderRadius: 2 }}>{text.slice(from, to)}</strong>{text.slice(to, end)}</> : text.slice(start, end)}
    </mark>
  )
}

function TextExcerpt({ excerpt }) {
  return (
    <div className="p-4 text-sm space-y-3" style={{ color: 'var(--color-text-primary)' }}>
      {excerpt.heading && <h4 className="font-semibold">{excerpt.heading}</h4>}
      {excerpt.before && <p style={secondary}>{excerpt.before}</p>}
      <p>{excerpt.text.slice(0, excerpt.start)}<Marked excerpt={excerpt} />{excerpt.text.slice(excerpt.end)}</p>
      {excerpt.after && <p style={secondary}>{excerpt.after}</p>}
    </div>
  )
}

function TableExcerpt({ excerpt }) {
  const lettered = excerpt.columns.some(Boolean)
  return (
    <div className="p-4 overflow-auto">
      <table className="text-sm" style={{ borderCollapse: 'collapse', color: 'var(--color-text-primary)' }}>
        <caption className="text-left pb-2" style={secondary}>
          {excerpt.sheet ? `Sheet ${excerpt.sheet}, part of ${excerpt.rows_total} rows` : excerpt.caption || excerpt.label || 'Table'}
        </caption>
        {lettered && (
          <thead><tr><th />{excerpt.columns.map((name) => <th key={name} scope="col" className="px-2 text-xs font-normal" style={secondary}>{name}</th>)}</tr></thead>
        )}
        <tbody>
          {excerpt.rows.map((row, index) => (
            <tr key={row.label || index}>
              {lettered && <th scope="row" className="px-2 text-xs font-normal" style={secondary}>{row.label}</th>}
              {row.cells.map((cell, column) => {
                const Tag = cell.header ? 'th' : 'td'
                return (
                  <Tag key={column} className="px-2 py-1 text-left" aria-current={cell.target || undefined}
                    style={{ border: '1px solid var(--color-border)', outline: cell.target ? '2px solid rgb(37,99,235)' : 'none',
                      backgroundColor: cell.target ? 'rgba(59,130,246,0.14)' : 'transparent' }}>{cell.text}</Tag>
                )
              })}
            </tr>
          ))}
        </tbody>
      </table>
      {excerpt.footnotes && <p className="text-xs mt-2" style={secondary}>{excerpt.footnotes}</p>}
    </div>
  )
}

/** The evidence for one cell, and the file it was read from with the quote marked. */
export default function SourcePane({ runId, cellRef, paper, rowNotes = [], onStep, onClose, width }) {
  const [evidence, setEvidence] = useState(null)
  const [error, setError] = useState(null)
  const [zoom, setZoom] = useState(1)
  const [findOpen, setFindOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [find, setFind] = useState(null)
  const [pdfFailed, setPdfFailed] = useState('')
  const pane = useRef(null)
  const findInput = useRef(null)
  const { paperId, rowId, field } = cellRef

  useEffect(() => {
    let cancelled = false
    // Wait a moment, so holding an arrow key does not load every cell on the way.
    const timer = setTimeout(async () => {
      try {
        const res = await getCellEvidence(runId, paperId, rowId, field)
        if (!cancelled) { setEvidence({ ...res.data, paperId, rowId }); setError(null) }
      } catch (e) {
        if (!cancelled) { setEvidence(null); setError(apiError(e, 'The source could not be loaded')) }
      }
    }, 150)
    return () => { cancelled = true; clearTimeout(timer) }
  }, [runId, paperId, rowId, field])

  const cell = evidence?.cell
  const file = evidence?.file
  const stale = cell && (cell.field !== field || evidence.rowId !== rowId || evidence.paperId !== paperId)
  const fileId = file?.file_id
  const spans = useMemo(() => (evidence ? [
    { kind: 'value', page: evidence.page, rects: evidence.value_rects, quote: evidence.cell.printed },
    { kind: 'quote', page: evidence.page, rects: evidence.rects, quote: evidence.cell.source_string },
  ] : []), [evidence])
  // The file belongs to the paper of the evidence shown, which arrives after the selection has moved on.
  const filePaper = evidence?.paperId
  const sourceKey = `${filePaper}:${fileId}`
  const loadPdf = useCallback(() => getDatasetSource(runId, filePaper, fileId), [runId, filePaper, fileId])
  useEffect(() => { setPdfFailed('') }, [sourceKey])
  const closeFind = () => { setFindOpen(false); setQuery(''); find?.clear?.(); requestAnimationFrame(() => pane.current?.focus()) }
  const openFind = () => { setFindOpen(true); setTimeout(() => findInput.current?.focus(), 0) }

  const onKeyDown = (e) => {
    const command = e.ctrlKey || e.metaKey
    if (e.key === 'Escape') { e.stopPropagation(); if (findOpen) closeFind(); else onClose() }
    else if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) { e.preventDefault(); onStep(e.key === 'ArrowUp' ? -1 : 1) }
    else if (command && e.key.toLowerCase() === 'f' && evidence?.can_show_pdf) { e.preventDefault(); openFind() }
    else if (!command && e.target.tagName !== 'INPUT' && (e.key === '+' || e.key === '=')) setZoom((z) => clampZoom(z + 0.25))
    else if (!command && e.target.tagName !== 'INPUT' && e.key === '-') setZoom((z) => clampZoom(z - 0.25))
  }
  const showsPdf = evidence?.can_show_pdf && pdfFailed !== sourceKey
  const reasons = cell && [cell.reason_text, conversionText(cell)].filter(Boolean)

  return (
    <section ref={pane} id="curator-source" tabIndex={-1} aria-label="Source" onKeyDown={onKeyDown} className="flex flex-col h-full border-l curator-pane"
      style={{ width, flexShrink: 0, borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-primary)', color: 'var(--color-text-primary)' }}>
      <div className="flex items-center gap-2 px-3 border-b" style={{ height: 44, borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-secondary)' }}>
        <h3 className="flex-1 truncate text-sm font-semibold">{field}, {paper?.title || paper?.label}</h3>
        <Button type="button" size="sm" variant="ghost" onClick={() => onStep(-1)}>Previous</Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => onStep(1)}>Next</Button>
        <Button type="button" size="sm" variant="ghost" onClick={onClose}>Close</Button>
      </div>
      <div className="p-3 text-sm space-y-2 overflow-y-auto border-b curator-stale" style={{ maxHeight: '40%', minHeight: 120, borderColor: 'var(--color-border)', opacity: stale ? 0.5 : 1 }}>
        <ErrorText>{error}</ErrorText>
        {!evidence && !error && <p style={secondary}>Loading the source</p>}
        {cell && (
          <>
            <p className="flex items-center gap-2">
              <CellStatus status={cell.status} />
              <strong>{cell.display ? `${cell.display} ${cell.unit}` : cell.printed || 'No value'}</strong>
              <span style={secondary}>{cell.status_label}</span>
            </p>
            {reasons.map((text) => <p key={text}>{text}</p>)}
            {cell.source_string && <blockquote className="font-mono text-xs p-2 rounded whitespace-pre-wrap" style={{ backgroundColor: 'var(--color-bg-secondary)' }}>&ldquo;{cell.source_string}&rdquo;</blockquote>}
            {cell.context && cell.context !== cell.source_string && <p className="text-xs" style={secondary}>Context: {cell.context}</p>}
            {[cell.spread, ...cell.notes].filter(Boolean).map((note) => <p key={note} className="text-xs" style={secondary}>Note: {note}</p>)}
            {rowNotes.map((note) => <p key={note} className="text-xs" style={secondary}>Note on this row: {note.replace(/\.$/, '')}</p>)}
            {cell.block_id && <p className="text-xs" style={secondary}>{locationText(cell, file)}</p>}
            {file && (
              <p className="text-xs" style={secondary}>
                {file.source}. {file.license || 'Licence not stated'}. {file.version_note && `${file.version_note}. `}
                {file.url && <a href={file.url} target="_blank" rel="noopener noreferrer" className="underline">Open original</a>}
              </p>
            )}
            <p className="text-xs" aria-live="polite">{evidence.note || (evidence.rects.length ? `Marked on PDF page ${evidence.page}.` : '')}</p>
          </>
        )}
      </div>
      {showsPdf && (
        <div className="flex items-center justify-end gap-2 px-3 border-b" style={{ height: 44, borderColor: 'var(--color-border)' }}>
          {findOpen ? (
            <FindBar value={query} onChange={(value) => { setQuery(value); find?.setQuery?.(value) }} matchCount={find?.matchCount || 0}
              currentMatch={find?.current || 0} onPrev={() => find?.prev?.()} onNext={() => find?.next?.()} onClose={closeFind} inputRef={findInput} />
          ) : <Button type="button" size="sm" variant="ghost" onClick={openFind}>Find</Button>}
          <ZoomControls zoom={zoom} min={ZOOM_MIN} max={ZOOM_MAX} onZoomIn={() => setZoom((z) => clampZoom(z + 0.25))}
            onZoomOut={() => setZoom((z) => clampZoom(z - 0.25))} onReset={() => setZoom(1)} />
        </div>
      )}
      <div className="flex-1 overflow-auto" style={{ backgroundColor: showsPdf ? 'var(--color-bg-secondary)' : 'var(--color-bg-primary)', padding: showsPdf ? 12 : 0 }}>
        {showsPdf && (
          <NativePdfViewer sourceKey={sourceKey} loadPdf={loadPdf} spans={spans} focusSpanIndex={0} focusPage={evidence.page || 1}
            zoom={zoom} onFindController={setFind} onUnavailable={() => setPdfFailed(sourceKey)} />
        )}
        {evidence?.can_show_pdf && !showsPdf && <p className="p-4 text-sm" style={secondary}>The PDF could not be shown. The quoted text and location are above.</p>}
        {evidence?.excerpt?.kind === 'text' && <TextExcerpt excerpt={evidence.excerpt} />}
        {evidence?.excerpt?.kind === 'table' && <TableExcerpt excerpt={evidence.excerpt} />}
      </div>
    </section>
  )
}
