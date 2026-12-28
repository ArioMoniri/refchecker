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

export function AddReferencePanel({ newRef, setNewRef, busyKey, onSave, onCancel }) {
  const disabled = busyKey === '__add__'
  // Two entry modes:
  //   'doi'    — paste a DOI, click Resolve, all fields auto-fill from CrossRef.
  //   'manual' — fill in title/authors/year/etc. by hand (the original form).
  // We default to 'doi' because that's the path the user explicitly asked
  // for ("Automated reference adding by only doi"); the manual form stays
  // available for cases where CrossRef doesn't have the paper.
  const [mode, setMode] = useState('doi')
  const [doiInput, setDoiInput] = useState(newRef.doi || '')
  const [resolving, setResolving] = useState(false)
  const [resolveError, setResolveError] = useState(null)
  const [resolved, setResolved] = useState(null) // { title, authors, year, venue }

  const handleResolve = async () => {
    const value = (doiInput || '').trim()
    if (!value) { setResolveError('Enter a DOI first'); return }
    setResolving(true); setResolveError(null); setResolved(null)
    try {
      const res = await resolveDoi(value)
      const meta = res?.data || {}
      const authorsText = Array.isArray(meta.authors) ? meta.authors.join(', ') : (meta.authors || '')
      setNewRef({
        ...newRef,
        title: meta.title || '',
        authors: authorsText,
        year: meta.year ? String(meta.year) : '',
        doi: meta.doi || value,
        arxiv_id: newRef.arxiv_id || '',
      })
      setResolved(meta)
    } catch (e) {
      setResolveError(e?.response?.data?.detail || e?.message || 'Resolution failed')
    } finally {
      setResolving(false)
    }
  }

  const handleAddAndResolve = async () => {
    // Convenience: if the user clicks Add reference with only a DOI typed
    // but never clicked Resolve, the backend will still fall back to
    // CrossRef inside the add endpoint — so just forward what we have.
    // setNewRef is async (React state batch), so we can't depend on
    // newRef.doi being updated by the time onSave reads it; pass the
    // typed DOI through onSave's override path instead. The parent's
    // handleAddRef accepts a patch and merges it over its closure of
    // newRef before building the request body.
    if (mode === 'doi' && doiInput && !newRef.doi) {
      const trimmed = doiInput.trim()
      setNewRef({ ...newRef, doi: trimmed })
      onSave({ doi: trimmed })
      return
    }
    onSave()
  }

  const switchMode = (next) => {
    setMode(next)
    setResolveError(null)
  }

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
        onValueChange={switchMode}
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
              onChange={e => setDoiInput(e.target.value)}
              onKeyDown={e => { if (e.key === 'Enter' && !resolving) handleResolve() }}
            />
            <button
              onClick={handleResolve}
              disabled={resolving || !doiInput.trim()}
              className="rc-btn rc-btn-form rc-btn-secondary rc-control"
            >
              {resolving ? 'Resolving…' : 'Resolve'}
            </button>
          </div>
          {resolveError && (
            <div className="mt-2 text-xs" style={{ color: 'var(--color-error)' }}>
              {resolveError}
            </div>
          )}
          {resolved && (
            <div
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
                  {(resolved.authors || []).slice(0, 6).join(', ')}
                  {(resolved.authors || []).length > 6 ? ', …' : ''}
                </div>
              )}
              <div style={{ color: 'var(--color-text-muted)', marginTop: 2 }}>
                {resolved.venue || '—'}{resolved.year ? ` · ${resolved.year}` : ''}
              </div>
            </div>
          )}
          <div className="mt-1 rc-hint">
            Title, authors, year and venue are filled in from Crossref.
            If you skip Resolve, the lookup runs when you add the reference.
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-2">
          <input
            className="rc-input"
            aria-label="Title"
            placeholder="Title"
            value={newRef.title}
            onChange={e => setNewRef({ ...newRef, title: e.target.value })}
          />
          <input
            className="rc-input"
            aria-label="Authors"
            placeholder="Authors (comma-separated)"
            value={newRef.authors}
            onChange={e => setNewRef({ ...newRef, authors: e.target.value })}
          />
          <input
            className="rc-input"
            aria-label="Year"
            placeholder="Year"
            value={newRef.year}
            onChange={e => setNewRef({ ...newRef, year: e.target.value })}
          />
          <input
            className="rc-input"
            aria-label="DOI"
            placeholder="DOI"
            value={newRef.doi}
            onChange={e => setNewRef({ ...newRef, doi: e.target.value })}
          />
          <input
            className="rc-input col-span-2"
            aria-label="arXiv ID"
            placeholder="arXiv ID (e.g. 2401.12345)"
            value={newRef.arxiv_id}
            onChange={e => setNewRef({ ...newRef, arxiv_id: e.target.value })}
          />
        </div>
      )}
      <div className="mt-2 flex gap-2 justify-end">
        <button
          onClick={onCancel}
          className="rc-btn rc-btn-form rc-btn-ghost rc-control"
        >
          Cancel
        </button>
        <button
          onClick={handleAddAndResolve}
          disabled={disabled}
          className="rc-btn rc-btn-form rc-btn-primary rc-control"
        >
          {disabled ? 'Adding…' : 'Add reference'}
        </button>
      </div>
    </div>
  )
}

export function SuggestAltPanel({ suggestFor, number, onClose }) {
  // Render suggestions in the user's currently-selected citation style so
  // the candidates can be copied straight into the bibliography without
  // any further formatting work.
  const format = useStyleStore(s => s.format)
  const styleOptions = useStyleStore(s => s.styleOptions)
  // The answer opens under the row that asked. Move focus there, so it is read
  // out and scrolled into view by the smallest amount.
  const panelRef = useRef(null)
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
  const renderInStyle = (c, i) => {
    try {
      return exportReferenceAsStyle(c, format, i, effectiveOpts)
    } catch {
      return c.title || ''
    }
  }
  const copyToClipboard = async (text) => {
    try { await navigator.clipboard.writeText(text) } catch { /* ignore */ }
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
        <div style={{ color: 'var(--color-text-muted)' }}>No alternatives found.</div>
      ) : (
        <ul className="space-y-2">
          {suggestFor.candidates.map((c, i) => {
            const styled = renderInStyle(c, i)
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
                    onClick={() => copyToClipboard(styled)}
                    className="rc-btn rc-btn-outline rc-control flex-shrink-0"
                    title="Copy this citation"
                  >
                    Copy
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
                      {c.source === 'llm' ? 'LLM' : c.source === 'semantic_scholar' ? 'S2' : c.source}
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
                      title="Shares N other references with this paper's bibliography (co-citation overlap)"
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
