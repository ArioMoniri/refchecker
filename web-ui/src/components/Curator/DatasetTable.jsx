import { useEffect, useRef } from 'react'
import Button from '../common/Button'
import CellStatus from './CellStatus'
import { PAPER_STATUS, otherChoices } from './model'

const ROW_HEIGHT = 36
const PAGE_STEP = 12
const cellStyle = { height: ROW_HEIGHT, borderBottom: '1px solid var(--color-border)', borderRight: '1px solid var(--color-border)' }

/** What a paper without rows shows. What the user can do comes before the reason, which can run past the edge. */
function messageText(paper) {
  if (paper.step) return `Working: ${paper.step}`
  const badFile = paper.status === 'no_text' && !paper.spec
  const extra = [paper.entered && `You entered "${paper.entered}".`, badFile && 'To use another file, choose Duplicate and edit; the copy reads all papers again.'].filter(Boolean).join(' ')
  if (extra) return `${PAPER_STATUS[paper.status]}. ${extra} ${paper.reason || ''}`.trim()
  return `${PAPER_STATUS[paper.status]}${paper.reason ? `: ${paper.reason}` : ''}`
}

/**
 * Read-only grid with one tab stop. Arrow keys move the active cell; Enter or
 * Space opens its source. `lines` come from tableLines().
 */
export default function DatasetTable({ fields, lines, offset, total, active, onActive, onOpen, onShowSteps, onChoose, paperWidth }) {
  const grid = useRef(null)
  const wantsFocus = useRef(false)
  const rowLines = lines.filter((line) => line.kind === 'row')
  const current = rowLines.some((line) => line.key === active?.rowId) && fields.some((f) => f.name === active?.field)
    ? active : rowLines[0] && { rowId: rowLines[0].key, field: fields[0].name, paperId: rowLines[0].paper.paper_id }

  useEffect(() => {
    if (!active) return
    const cell = grid.current?.querySelector(`[data-cell="${active.rowId}|${active.field}"]`)
    cell?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' })
    if (wantsFocus.current) cell?.focus({ preventScroll: true })
    wantsFocus.current = false
  }, [active])

  const go = (rowIndex, columnIndex) => {
    const line = rowLines[Math.min(rowLines.length - 1, Math.max(0, rowIndex))]
    const field = fields[Math.min(fields.length - 1, Math.max(0, columnIndex))]
    wantsFocus.current = true
    onActive({ rowId: line.key, field: field.name, paperId: line.paper.paper_id })
  }
  const onKeyDown = (e) => {
    if (!current || !e.target.closest('[data-cell]')) return
    const row = rowLines.findIndex((line) => line.key === current.rowId)
    const column = fields.findIndex((f) => f.name === current.field)
    const jump = e.ctrlKey || e.metaKey
    const moves = {
      ArrowUp: [row - 1, column], ArrowDown: [row + 1, column], ArrowLeft: [row, column - 1], ArrowRight: [row, column + 1],
      Home: [jump ? 0 : row, 0], End: [jump ? rowLines.length : row, fields.length],
      PageUp: [row - PAGE_STEP, column], PageDown: [row + PAGE_STEP, column],
    }
    if (moves[e.key] && !e.altKey) { e.preventDefault(); go(...moves[e.key]) }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onOpen(current) }
    else if (jump && e.key.toLowerCase() === 'c' && !window.getSelection()?.toString()) {
      navigator.clipboard?.writeText(rowLines[row].row.cells[current.field]?.display || '')
    }
  }

  return (
    <div ref={grid} role="grid" aria-label="Extracted rows" aria-readonly="true" aria-rowcount={total + 1} aria-colcount={fields.length + 2}
      onKeyDown={onKeyDown} className="text-sm" style={{ display: 'table', borderCollapse: 'separate', borderSpacing: 0, minWidth: '100%', color: 'var(--color-text-primary)' }}>
      <div role="rowgroup" style={{ display: 'table-header-group' }}>
        <div role="row" aria-rowindex={1} style={{ display: 'table-row' }}>
          {[{ name: 'Paper', sticky: true }, { name: 'Row' }, ...fields.map((f) => ({ name: f.name, unit: f.unit }))].map((column, index) => (
            <div key={column.name} role="columnheader" aria-colindex={index + 1} className="px-2 text-left text-xs font-medium whitespace-nowrap align-middle"
              style={{ ...cellStyle, display: 'table-cell', height: 40, position: 'sticky', top: 0, left: column.sticky ? 0 : undefined,
                zIndex: column.sticky ? 3 : 2, backgroundColor: 'var(--color-bg-secondary)', color: 'var(--color-text-secondary)' }}>
              {column.name}{column.unit && <span className="block font-normal">{column.unit}</span>}
            </div>
          ))}
        </div>
      </div>
      <div role="rowgroup" style={{ display: 'table-row-group' }}>
        {lines.map((line, index) => (
          <div key={line.key} role="row" aria-rowindex={offset + index + 2} style={{ display: 'table-row' }}>
            <div role="rowheader" aria-colindex={1} className="px-2 truncate align-middle" title={line.paper.title || line.paper.label}
              style={{ ...cellStyle, display: 'table-cell', position: 'sticky', left: 0, zIndex: 1, width: paperWidth, maxWidth: paperWidth, backgroundColor: 'var(--color-bg-primary)' }}>
              {line.paper.title || line.paper.label}
            </div>
            {line.kind === 'message' ? (
              // Spans the remaining columns by overflowing the first of them; the empty ones carry the line.
              <>
              <div role="gridcell" aria-colindex={2} aria-colspan={fields.length + 1} style={{ ...cellStyle, display: 'table-cell', borderRight: 'none', maxWidth: 48, overflow: 'visible', whiteSpace: 'nowrap', position: 'relative', color: 'var(--color-text-secondary)' }} className="px-2 align-middle">
                {/* The buttons come first: a long message can run past the edge. */}
                {onChoose && otherChoices(line.paper).length > 0 && <Button type="button" size="sm" variant="outline" onClick={() => onChoose(line.paper)}>{line.paper.entered ? 'Choose another paper' : 'Choose the paper'}</Button>}
                {line.paper.trace?.length > 0 && <Button type="button" size="sm" variant="ghost" onClick={() => onShowSteps(line.paper)}>Show steps</Button>}{' '}
                <span title={line.paper.reason || undefined}>{messageText(line.paper)}</span>
              </div>
              {fields.map((field) => <div key={field.name} aria-hidden="true" style={{ ...cellStyle, display: 'table-cell', borderRight: 'none' }} />)}
              </>
            ) : (
              <>
                <div role="gridcell" aria-colindex={2} className="px-2 tabular-nums align-middle" title={line.row.warnings.join('\n') || undefined}
                  style={{ ...cellStyle, display: 'table-cell', width: 48, color: 'var(--color-text-secondary)' }}>
                  {line.number}{line.row.warnings.length > 0 && <span aria-label={line.row.warnings.join('. ')}> *</span>}
                </div>
                {fields.map((field, column) => {
                  const cell = line.row.cells[field.name]
                  const selected = current?.rowId === line.key && current.field === field.name
                  const shown = cell.display || (cell.status === 'not_found' ? '' : cell.printed)
                  const numeric = ['number', 'integer'].includes(field.type)
                  return (
                    <div key={field.name} role="gridcell" aria-colindex={column + 3} aria-selected={!!active && selected} tabIndex={selected ? 0 : -1}
                      data-cell={`${line.key}|${field.name}`}
                      aria-label={`${field.name}, ${shown || 'no value'}${cell.unit ? ` ${cell.unit}` : ''}, ${cell.status_label}`}
                      title={cell.reason_text || cell.status_label}
                      onClick={() => { const next = { rowId: line.key, field: field.name, paperId: line.paper.paper_id }; onActive(next); onOpen(next) }}
                      className="px-2 cursor-pointer align-middle rc-control"
                      style={{ ...cellStyle, display: 'table-cell', maxWidth: 260,
                        backgroundColor: active && selected ? 'var(--color-bg-tertiary)' : 'transparent',
                        boxShadow: active && selected ? 'inset 0 0 0 2px var(--color-accent)' : 'none' }}>
                      <span className="flex items-center gap-2">
                        <CellStatus status={cell.status} />
                        <span className={`truncate flex-1 ${numeric ? 'text-right tabular-nums' : ''}`}
                          style={cell.status === 'verified' ? undefined : { color: 'var(--color-text-secondary)', fontStyle: 'italic' }}>{shown}</span>
                      </span>
                    </div>
                  )
                })}
              </>
            )}
          </div>
        ))}
      </div>
    </div>
  )
}
