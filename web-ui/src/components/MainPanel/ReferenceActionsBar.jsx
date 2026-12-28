import { memo, useEffect, useRef, useState } from 'react'
import { openExternal } from '../../utils/tauriBridge'
import { useStyleStore } from '../../stores/useStyleStore'
import {
  CITATION_STYLE_DEFAULTS,
  CITATION_STYLES,
  exportReferenceAsStyle,
} from '../../utils/formatters'
import { resolveDoi } from '../../utils/api'
import Icon, { Spinner } from '../common/Icon'
import SegmentedControl from '../common/SegmentedControl'
import { scrollBehavior } from '../../utils/motion'
import { errorText } from '../../utils/errorText'
import useCopy from '../../hooks/useCopy'

/** "Jane Roe; Ali Doe" or "Jane Roe, Ali Doe". Semicolons keep "Roe, J." whole. */
const readAuthors = (text) => text.split(text.includes(';') ? ';' : ',').map((name) => name.trim()).filter(Boolean)

/**
 * Add one reference, by DOI or by hand. `onSave` gets exactly what this form
 * shows: a record that was looked up counts only for the DOI it was looked up
 * for, and anything left over from the other way of entering is not sent.
 */
export function AddReferencePanel({ newRef, setNewRef, busyKey, onSave, onCancel }) {
  const adding = busyKey === '__add__'
  const [mode, setMode] = useState('doi')
  const [doiInput, setDoiInput] = useState('')
  const [resolving, setResolving] = useState(false)
  const [resolveError, setResolveError] = useState(null)
  const [found, setFound] = useState(null) // { typed, record }
  const [yearError, setYearError] = useState(false)

  const typed = doiInput.trim()
  const latest = useRef(typed)
  const changeDoi = (value) => {
    setDoiInput(value)
    latest.current = value.trim()
    setResolveError(null)
  }
  const resolved = found && found.typed === typed ? found.record : null
  const setField = (field) => (e) => { setNewRef({ ...newRef, [field]: e.target.value }); if (field === 'year') setYearError(false) }
  const hasManual = ['title', 'doi', 'arxiv_id'].some((field) => (newRef[field] || '').trim())

  const handleResolve = async () => {
    if (!typed) return
    setResolving(true); setResolveError(null); setFound(null)
    try {
      const { data } = await resolveDoi(typed)
      if (latest.current === typed) setFound({ typed, record: data || {} })
    } catch (e) {
      if (latest.current === typed) {
        setResolveError(e?.response?.status === 404
          ? 'Crossref has no record that could be read for this DOI. Check it for typing mistakes, or use Manual entry.'
          : errorText(e))
      }
    } finally {
      setResolving(false)
    }
  }

  const add = () => {
    if (mode === 'doi') {
      const { title, authors, year, venue, doi, cited_url } = resolved || {}
      onSave({ title, authors, year, venue, cited_url, doi: doi || typed })
      return
    }
    const year = (newRef.year || '').trim()
    if (year && !/^\d{4}$/.test(year)) { setYearError(true); return }
    onSave({ ...newRef, year, authors: readAuthors(newRef.authors || '') })
  }

  const manualField = (field, label, placeholder, extra = {}) => (
    <input className={`rc-input ${extra.wide ? 'col-span-2' : ''}`} aria-label={label} placeholder={placeholder}
      value={newRef[field] || ''} onChange={setField(field)} />
  )

  return (
    <div
      className="px-4 py-3 border-t text-sm"
      style={{ borderColor: 'var(--color-border)', background: 'var(--color-bg-tertiary)' }}
    >
      <SegmentedControl
        size="sm"
        aria-label="How to add the reference"
        className="mb-3"
        value={mode}
        onValueChange={(next) => { setMode(next); setResolveError(null) }}
        items={[{ value: 'doi', label: 'By DOI' }, { value: 'manual', label: 'Manual entry' }]}
      />

      {mode === 'doi' ? (
        <div>
          <div className="flex gap-2">
            <input
              className="rc-input flex-1"
              aria-label="DOI"
              placeholder="DOI (e.g. 10.5555/example) or https://doi.org/..."
              value={doiInput}
              onChange={e => changeDoi(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !resolving) handleResolve() }}
            />
            <button
              type="button"
              onClick={handleResolve}
              disabled={resolving || !typed}
              className="rc-btn rc-btn-form rc-btn-secondary rc-control"
            >
              {resolving ? 'Resolving…' : 'Resolve'}
            </button>
          </div>
          {resolveError && (
            <div role="alert" className="mt-2 text-xs" style={{ color: 'var(--color-error)' }}>
              {resolveError}
            </div>
          )}
          {resolved && (
            <div
              role="status"
              className="mt-2 p-2 rounded text-xs"
              style={{
                background: 'var(--color-bg-secondary)',
                border: '1px solid var(--color-border)',
                color: 'var(--color-text-primary)',
              }}
            >
              <div style={{ fontWeight: 500 }}>{resolved.title || 'No title on record'}</div>
              {(resolved.authors || []).length > 0 && (
                <div style={{ color: 'var(--color-text-muted)', marginTop: 2 }}>
                  {resolved.authors.slice(0, 6).join(', ')}
                  {resolved.authors.length > 6 ? ', …' : ''}
                </div>
              )}
              <div style={{ color: 'var(--color-text-muted)', marginTop: 2 }}>
                {resolved.venue || 'No venue on record'}{resolved.year ? ` · ${resolved.year}` : ''}
              </div>
            </div>
          )}
          <div className="mt-1 rc-hint">
            Title, authors, year and venue are filled in from Crossref.
            If you skip Resolve, the lookup runs when you add the reference.
          </div>
        </div>
      ) : (
        <div>
          <div className="grid grid-cols-2 gap-2">
            {manualField('title', 'Title', 'Title')}
            {manualField('authors', 'Authors', 'Authors (Jane Roe; Ali Doe)')}
            {manualField('venue', 'Journal or venue', 'Journal or venue')}
            {manualField('year', 'Year', 'Year')}
            {manualField('doi', 'DOI', 'DOI')}
            {manualField('arxiv_id', 'arXiv ID', 'arXiv ID (e.g. 2401.12345)')}
          </div>
          {yearError
            ? <div role="alert" className="mt-1 text-xs" style={{ color: 'var(--color-error)' }}>Enter the year as four digits, for example 2021, or leave it empty.</div>
            : <div className="mt-1 rc-hint">Give at least a title, a DOI or an arXiv ID.</div>}
        </div>
      )}
      <div className="mt-2 flex gap-2 justify-end">
        <button
          type="button"
          onClick={onCancel}
          className="rc-btn rc-btn-form rc-btn-ghost rc-control"
        >
          Cancel
        </button>
        <button
          type="button"
          onClick={add}
          disabled={adding || resolving || !(mode === 'doi' ? typed : hasManual)}
          className="rc-btn rc-btn-form rc-btn-primary rc-control"
        >
          {adding ? 'Adding…' : 'Add to this check'}
        </button>
      </div>
    </div>
  )
}

const SOURCE_NAMES = { llm: 'Suggested by the language model', semantic_scholar: 'Semantic Scholar', crossref: 'Crossref' }

export function SuggestAltPanel({ suggestFor, number, onClose }) {
  // Render suggestions in the user's currently-selected citation style so
  // the candidates can be copied straight into the bibliography without
  // any further formatting work.
  const format = useStyleStore(s => s.format)
  const styleOptions = useStyleStore(s => s.styleOptions)
  // The answer opens under the row that asked. Move focus there, so it is read
  // out and scrolled into view by the smallest amount.
  const panelRef = useRef(null)
  const { copy, label } = useCopy()
  useEffect(() => {
    panelRef.current?.focus({ preventScroll: true })
    panelRef.current?.scrollIntoView?.({ block: 'nearest', behavior: scrollBehavior() })
  }, [suggestFor])
  if (!suggestFor) return null
  const styleLabel = CITATION_STYLES.find(s => s.id === format)?.label || (format.startsWith('custom:') ? 'Custom' : format)
  const effectiveOpts = {
    ...(CITATION_STYLE_DEFAULTS[format] || {}),
    ...(styleOptions || {}),
  }
  const renderInStyle = (c) => {
    try {
      return exportReferenceAsStyle(c, format, number - 1, effectiveOpts)
    } catch {
      return c.title || ''
    }
  }
  return (
    <section
      ref={panelRef}
      tabIndex={-1}
      aria-label={`Suggested alternatives for reference ${number}`}
      className="px-4 py-3 border-t text-sm"
      style={{ borderColor: 'var(--color-border)', background: 'var(--color-bg-tertiary)', outline: 'none' }}
    >
      <div className="flex items-center justify-between mb-2">
        <h4 className="rc-section-title">Suggested alternatives for reference {number}</h4>
        <div className="flex items-center gap-2">
          <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
            rendered as {styleLabel}
          </span>
          <button
            onClick={onClose}
            className="rc-btn rc-btn-outline rc-control"
          >
            Close
          </button>
        </div>
      </div>
      {(!suggestFor.candidates || suggestFor.candidates.length === 0) ? (
        <div style={{ color: 'var(--color-text-secondary)' }}>
          No matching paper was found. The cited title may be too generic, or the work may not be in the indexes searched (Semantic Scholar and Crossref).
        </div>
      ) : (
        <ul className="space-y-2">
          {suggestFor.candidates.map((c, i) => {
            const styled = renderInStyle(c)
            return (
              <li
                key={i}
                className="flex flex-col gap-1 rounded-md p-2"
                style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)' }}
              >
                <div className="flex items-start justify-between gap-2">
                  <div
                    className="flex-1 min-w-0"
                    style={{
                      color: 'var(--color-text-primary)',
                      fontFamily: format === 'bibtex' || format === 'bibitem' ? 'var(--font-mono)' : undefined,
                      fontSize: format === 'bibtex' || format === 'bibitem' ? '0.78rem' : undefined,
                      whiteSpace: 'pre-wrap',
                      wordBreak: 'break-word',
                    }}
                  >
                    {styled}
                  </div>
                  <button
                    type="button"
                    onClick={() => copy(styled, i)}
                    className="rc-btn rc-btn-outline rc-control flex-shrink-0"
                    title="Copy this citation"
                  >
                    {label('Copy', i)}
                  </button>
                </div>
                <div className="flex items-center gap-2 flex-wrap text-xs" style={{ color: 'var(--color-text-muted)' }}>
                  {c.source && (
                    <span
                      className="px-1.5 py-0.5 rounded"
                      style={{
                        background: 'var(--color-bg-tertiary)',
                        border: '1px solid var(--color-border)',
                      }}
                    >
                      {SOURCE_NAMES[c.source] || c.source}
                    </span>
                  )}
                  {typeof c.overlap === 'number' && c.overlap > 0 && (
                    <span
                      className="px-1.5 py-0.5 rounded"
                      style={{
                        background: 'var(--color-bg-tertiary)',
                        color: 'var(--color-text-primary)',
                        border: '1px solid var(--color-border)',
                      }}
                      title="How many works it cites that this paper also cites"
                    >
                      shares {c.overlap} ref{c.overlap === 1 ? '' : 's'}
                      {c.overlap_winner ? ' · best match' : ''}
                    </span>
                  )}
                  {c.url && (
                    <a
                      href={c.url}
                      onClick={e => { e.preventDefault(); openExternal(c.url) }}
                      style={{ color: 'var(--color-accent)' }}
                    >
                      {c.url.length > 80 ? `${c.url.slice(0, 80)}…` : c.url}
                    </a>
                  )}
                </div>
                {c.reason && (
                  <div style={{ color: 'var(--color-text-muted)', fontSize: 12 }}>
                    {c.reason}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      )}
    </section>
  )
}

/**
 * Actions under a reference. Memoized: it renders once per row, and only its
 * own busy flags should make a row draw again.
 */
export const ReferenceRowActions = memo(function ReferenceRowActions({
  reference,
  displayIndex,
  selectedCheckId,
  onSuggest,
  onRemove,
  onReverify,
  // Per-action busy flags so Re-verify and Suggest-alternative can
  // run in parallel on the same row without each disabling/clobbering
  // the other's spinner (#18). globalBusy blocks every per-row action
  // while Add or Restore is in flight so we don't race those state
  // resets.
  reverifyBusy = false,
  suggestBusy = false,
  removeBusy = false,
  globalBusy = false,
}) {
  const disableFor = (busy) => busy || !selectedCheckId || globalBusy
  const actions = [
    { label: 'Re-verify', icon: 'refresh', busy: reverifyBusy, run: onReverify, title: 'Re-verify this reference now' },
    { label: 'Suggest alternative', icon: 'search', busy: suggestBusy, run: onSuggest, title: 'Suggest a real paper the author might have meant' },
    { label: 'Remove', icon: 'trash', busy: removeBusy, run: onRemove, title: 'Remove this reference from the check', danger: true },
  ]
  return (
    <div className="rc-row-actions">
      {actions.map(({ label, icon, busy, run, title, danger }) => (
        <button
          key={label}
          type="button"
          onClick={() => run(reference, displayIndex)}
          disabled={disableFor(busy)}
          aria-busy={busy || undefined}
          className={`rc-btn rc-btn-sm rc-control ${danger ? 'rc-btn-danger' : 'rc-btn-ghost'}`}
          title={title}
        >
          {busy ? <Spinner size={14} /> : <Icon name={icon} size={14} />}
          {label}
        </button>
      ))}
    </div>
  )
}, (prev, next) => (
  prev.reference === next.reference
  && prev.displayIndex === next.displayIndex
  && prev.selectedCheckId === next.selectedCheckId
  && prev.reverifyBusy === next.reverifyBusy
  && prev.suggestBusy === next.suggestBusy
  && prev.removeBusy === next.removeBusy
  && prev.globalBusy === next.globalBusy
))
