import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import GlassSurface from './GlassSurface'

// A little longer than the slide itself (--dur-3).
const THUMB_TRAVEL_MS = 360

/**
 * One choice out of a few, under a glass thumb that slides to the selection.
 *
 * `semantics` decides the roles, so the control can stand in for whatever it
 * replaces without changing its accessible name:
 *  - 'tabs'    tablist / tab / aria-selected, arrow keys move and select
 *  - 'radio'   radiogroup / radio / aria-checked, arrow keys move and select
 *  - 'buttons' plain buttons with aria-pressed, each its own Tab stop
 *
 * @param {{value: string, label: React.ReactNode, count?: number|null, disabled?: boolean, title?: string, id?: string, controls?: string}[]} items
 */
export default function SegmentedControl({
  items,
  value,
  onValueChange,
  semantics = 'buttons',
  size = 'md',
  fill = false,
  disabled = false,
  className = '',
  ...props
}) {
  const track = useRef(null)
  const [thumb, setThumb] = useState(null)
  const [moving, setMoving] = useState(false)
  const settled = useRef(value)
  useEffect(() => {
    if (settled.current === value) return undefined
    settled.current = value
    setMoving(true)
    const timer = setTimeout(() => setMoving(false), THUMB_TRAVEL_MS)
    return () => clearTimeout(timer)
  }, [value])

  // Measured, not computed: labels differ in width and change with the counts.
  useLayoutEffect(() => {
    const root = track.current
    if (!root) return undefined
    const measure = () => {
      const active = root.querySelector('[data-active="true"]')
      if (!active || !active.offsetWidth) { setThumb(null); return }
      setThumb((prev) => {
        const next = { x: active.offsetLeft, width: active.offsetWidth }
        return prev && prev.x === next.x && prev.width === next.width ? prev : next
      })
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return undefined
    const observer = new ResizeObserver(measure)
    observer.observe(root)
    Array.from(root.querySelectorAll('.rc-seg-item')).forEach((el) => observer.observe(el))
    return () => observer.disconnect()
  }, [value, items.length])

  const roving = semantics !== 'buttons'
  const onKeyDown = (event) => {
    if (!roving) return
    const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key]
    if (!step && event.key !== 'Home' && event.key !== 'End') return
    const usable = items.filter((item) => !item.disabled)
    if (usable.length === 0) return
    event.preventDefault()
    const at = usable.findIndex((item) => item.value === value)
    const next = event.key === 'Home' ? usable[0]
      : event.key === 'End' ? usable[usable.length - 1]
        : usable[(at + step + usable.length) % usable.length]
    onValueChange?.(next.value)
    track.current?.querySelector(`[data-value="${CSS.escape(next.value)}"]`)?.focus()
  }

  const hasActive = items.some((item) => item.value === value)
  return (
    <div
      ref={track}
      role={semantics === 'tabs' ? 'tablist' : semantics === 'radio' ? 'radiogroup' : 'group'}
      className={`rc-seg rc-seg-${size} ${fill ? 'rc-seg-fill' : ''} ${className}`.trim()}
      onKeyDown={onKeyDown}
      {...props}
    >
      {thumb && (
        <span
          className="rc-seg-thumb"
          aria-hidden="true"
          style={{ width: thumb.width, transform: `translateX(${thumb.x}px)` }}
        >
          <GlassSurface kind="control" moving={moving} />
        </span>
      )}
      {items.map((item, i) => {
        const active = item.value === value
        const state = semantics === 'tabs' ? { role: 'tab', 'aria-selected': active }
          : semantics === 'radio' ? { role: 'radio', 'aria-checked': active }
            : { 'aria-pressed': active }
        return (
          <button
            key={item.value}
            type="button"
            id={item.id}
            aria-controls={item.controls}
            className="rc-seg-item no-hover-fx"
            data-value={item.value}
            data-active={active}
            disabled={disabled || item.disabled}
            title={item.title}
            tabIndex={roving ? (active || (!hasActive && i === 0) ? 0 : -1) : undefined}
            onClick={() => onValueChange?.(item.value)}
            {...state}
          >
            <span className="rc-seg-label">{item.label}</span>
            {item.count != null && <span className="rc-seg-count">{item.count}</span>}
          </button>
        )
      })}
    </div>
  )
}
