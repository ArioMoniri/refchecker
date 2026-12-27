import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { isEventInside } from '../../utils/clickOutside'
import Icon from './Icon'

const MAX_VISIBLE = 200

function formatContext(tokens) {
  if (!tokens) return null
  if (tokens >= 1_000_000) return `${+(tokens / 1_000_000).toFixed(1)}M ctx`
  if (tokens >= 1_000) return `${Math.round(tokens / 1_000)}K ctx`
  return `${tokens} ctx`
}

/** Accepts plain ids or `{id, display_name, created, context_window}` entries. */
function normalizeEntries(entries) {
  const seen = new Set()
  const out = []
  for (const entry of entries || []) {
    const item = typeof entry === 'string' ? { id: entry } : entry
    if (!item?.id || seen.has(item.id)) continue
    seen.add(item.id)
    out.push(item)
  }
  return out
}

/**
 * Searchable model picker.
 *
 * The text box is the value: any model id can be typed, whether or not it is
 * in the list, so a model released after this build is never blocked. The
 * list only offers suggestions, taken from the provider's live model list
 * (or the curated fallback when that lookup fails), and the badge says which.
 * `defaultModel` is the id the server uses when the box is left empty.
 *
 * The list is portalled to <body> so a scrolling dialog cannot cut it off, and
 * solid because it holds text to compare.
 */
export default function ModelCombobox({
  id,
  name = 'model',
  value,
  onChange,
  entries = [],
  source = null,
  loading = false,
  error = null,
  note = null,
  onRefresh,
  defaultModel = null,
  placeholder = '',
  disabled = false,
}) {
  const listId = useId()
  const rootRef = useRef(null)
  const inputRef = useRef(null)
  const listRef = useRef(null)
  const [place, setPlace] = useState(null)
  const [open, setOpen] = useState(false)
  const [filtering, setFiltering] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)

  const items = useMemo(() => normalizeEntries(entries), [entries])
  const query = filtering ? (value || '').trim().toLowerCase() : ''
  const matches = useMemo(() => {
    if (!query) return items
    return items.filter(item => (
      item.id.toLowerCase().includes(query) ||
      (item.display_name || '').toLowerCase().includes(query)
    ))
  }, [items, query])
  const visible = matches.slice(0, MAX_VISIBLE)
  const typed = (value || '').trim()
  const isCustom = !!typed && items.length > 0 && !items.some(item => item.id === typed)

  useEffect(() => {
    if (!open) return undefined
    const onPointerDown = (event) => {
      if (rootRef.current && !isEventInside(event, rootRef.current)
        && !(listRef.current && isEventInside(event, listRef.current))) setOpen(false)
    }
    document.addEventListener('mousedown', onPointerDown)
    return () => document.removeEventListener('mousedown', onPointerDown)
  }, [open])

  useLayoutEffect(() => {
    if (!open) return undefined
    const compute = () => {
      const box = inputRef.current?.getBoundingClientRect()
      if (!box) return
      const below = window.innerHeight - box.bottom - 12
      const above = box.top - 12
      const up = below < 200 && above > below
      setPlace({
        left: box.left,
        width: box.width,
        maxHeight: Math.min(320, Math.max(120, up ? above : below)),
        ...(up ? { bottom: window.innerHeight - box.top + 4 } : { top: box.bottom + 4 }),
      })
    }
    compute()
    window.addEventListener('resize', compute)
    window.addEventListener('scroll', compute, true)
    return () => {
      window.removeEventListener('resize', compute)
      window.removeEventListener('scroll', compute, true)
    }
  }, [open])

  const moveTo = (index) => {
    setActiveIndex(index)
    // Only for keys: scrolling under a resting mouse would change the highlight.
    requestAnimationFrame(() => document.getElementById(`${listId}-${index}`)?.scrollIntoView?.({ block: 'nearest' }))
  }

  const choose = (modelId) => {
    onChange(modelId)
    setOpen(false)
    setFiltering(false)
    setActiveIndex(-1)
  }

  const handleInput = (event) => {
    onChange(event.target.value)
    setFiltering(true)
    setOpen(true)
    setActiveIndex(-1)
  }

  const handleKeyDown = (event) => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault()
      if (!open) {
        setOpen(true)
        return
      }
      if (visible.length === 0) return
      const step = event.key === 'ArrowDown' ? 1 : -1
      moveTo(activeIndex < 0 && step < 0 ? visible.length - 1 : (activeIndex + step + visible.length) % visible.length)
    } else if ((event.key === 'Home' || event.key === 'End') && open && activeIndex >= 0) {
      // Without a highlighted option these keep moving the text cursor.
      event.preventDefault()
      moveTo(event.key === 'Home' ? 0 : visible.length - 1)
    } else if (event.key === 'Enter') {
      // Only intercept Enter when a suggestion is highlighted; otherwise the
      // typed id stands and the surrounding form submits as usual.
      if (open && activeIndex >= 0 && visible[activeIndex]) {
        event.preventDefault()
        choose(visible[activeIndex].id)
      }
    } else if (event.key === 'Escape' && open) {
      event.preventDefault()
      event.stopPropagation()
      setOpen(false)
    }
  }

  const badge = loading
    ? { label: 'Loading…', color: 'var(--color-text-muted)' }
    : source === 'live'
      ? { label: 'Live list', color: 'var(--color-text-secondary)' }
      : source === 'fallback'
        ? { label: 'Fallback list', color: 'var(--color-warning)' }
        : null

  const status = loading
    ? 'Asking the provider for its current models…'
    : source === 'live'
      ? `${items.length} model${items.length === 1 ? '' : 's'} reported by the provider, newest first. Any other model id can be typed.`
      : source === 'fallback'
        ? `Built-in list of ${items.length} model${items.length === 1 ? '' : 's'}; the provider could not be queried, so newer models may be missing. Any model id can be typed.`
        : 'Type any model id, or use Refresh to load the provider\'s current models.'

  return (
    <div ref={rootRef}>
      <div className="flex gap-2">
        <div className="relative flex-1 min-w-0">
          <input
            ref={inputRef}
            type="text"
            id={id}
            name={name}
            role="combobox"
            aria-expanded={open}
            aria-controls={listId}
            aria-autocomplete="list"
            aria-activedescendant={open && activeIndex >= 0 ? `${listId}-${activeIndex}` : undefined}
            autoComplete="off"
            spellCheck={false}
            value={value}
            disabled={disabled}
            onChange={handleInput}
            onFocus={() => { setOpen(true); setFiltering(false) }}
            onClick={() => setOpen(true)}
            onKeyDown={handleKeyDown}
            placeholder={placeholder}
            className="rc-input"
          />
          {open && createPortal(
            <ul
              ref={listRef}
              id={listId}
              role="listbox"
              aria-label="Available models"
              className="rc-combo-list"
              style={place || { visibility: 'hidden' }}
            >
              {isCustom && visible.length === 0 && (
                <li
                  className="px-3 py-2 text-xs"
                  style={{ color: 'var(--color-text-muted)', borderBottom: '1px solid var(--color-border)' }}
                >
                  “{typed}” is not in the list and will be used as typed.
                </li>
              )}
              {visible.map((item, index) => {
                const isDefault = item.id === defaultModel
                const detailsId = `${listId}-${index}-details`
                const details = [item.created, formatContext(item.context_window)].filter(Boolean).join(' · ')
                const showName = item.display_name && item.display_name !== item.id
                return (
                  <li
                    key={item.id}
                    id={`${listId}-${index}`}
                    role="option"
                    aria-label={item.id}
                    aria-selected={item.id === typed}
                    aria-describedby={showName || details || isDefault ? detailsId : undefined}
                    // mousedown, not click: the choice must land before the input blurs.
                    onMouseDown={(event) => { event.preventDefault(); choose(item.id) }}
                    onMouseEnter={() => setActiveIndex(index)}
                    className="px-3 py-2 cursor-pointer flex items-center justify-between gap-3"
                    style={{
                      backgroundColor: index === activeIndex ? 'var(--color-bg-tertiary)' : 'transparent',
                      color: 'var(--color-text-primary)',
                    }}
                  >
                    <span className="min-w-0">
                      <span className="block text-[13px] truncate" style={{ fontWeight: item.id === typed ? 500 : 400 }}>
                        {item.id}
                      </span>
                      {(showName || details || isDefault) && (
                        <span id={detailsId} className="block text-xs truncate" style={{ color: 'var(--color-text-muted)' }}>
                          {isDefault && <span className="rc-tag mr-1.5">Default</span>}
                          {showName && <span>{item.display_name}</span>}
                          {showName && details && ' · '}
                          {details && <span>{details}</span>}
                        </span>
                      )}
                    </span>
                    {item.id === typed && <Icon name="check" size={14} />}
                  </li>
                )
              })}
              {visible.length === 0 && !isCustom && (
                <li className="px-3 py-2 text-xs" style={{ color: 'var(--color-text-muted)' }}>
                  {loading ? 'Loading models…' : items.length === 0 ? 'No models listed yet. Type a model id.' : 'No listed model matches.'}
                </li>
              )}
              {matches.length > visible.length && (
                <li className="px-3 py-2 text-xs" style={{ color: 'var(--color-text-muted)' }}>
                  {matches.length - visible.length} more. Keep typing to narrow the list.
                </li>
              )}
            </ul>,
            document.body,
          )}
        </div>
        {onRefresh && (
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading || disabled}
            className="rc-btn rc-btn-form rc-btn-outline rc-control flex-none"
            title="Ask the provider for its current model list, using the API key and endpoint of this configuration."
          >
            {loading ? 'Loading…' : 'Refresh'}
          </button>
        )}
      </div>
      <p className="mt-1 text-xs" style={{ color: 'var(--color-text-muted)' }} aria-live="polite">
        {badge && (
          <span
            data-testid="model-list-source"
            className="inline-block mr-2 px-1.5 rounded border font-medium"
            style={{ color: badge.color, borderColor: badge.color }}
          >
            {badge.label}
          </span>
        )}
        {status}
      </p>
      {note && !error && (
        <p className="mt-1 text-xs" style={{ color: 'var(--color-text-muted)' }}>{note}</p>
      )}
      {error && (
        <p className="mt-1 text-xs" style={{ color: 'var(--color-error)', wordBreak: 'break-word' }}>
          Live lookup failed: {error}
        </p>
      )}
    </div>
  )
}
