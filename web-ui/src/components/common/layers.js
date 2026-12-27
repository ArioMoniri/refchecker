import { useEffect, useRef } from 'react'

/*
 * Escape closes one layer at a time: the most recently opened. Each overlay
 * registers itself here instead of listening on the document by itself, where
 * a menu inside a dialog would close both.
 */
const stack = []

function onKeyDown(event) {
  if (event.key !== 'Escape' || stack.length === 0) return
  // A native modal dialog (the confirm dialog) sits above everything here and
  // answers Escape by itself.
  if (document.querySelector('dialog[open]')) return
  const top = stack[stack.length - 1]
  if (!top.current.enabled) return
  event.stopPropagation()
  top.current.onEscape?.(event)
}

export function useEscapeLayer(open, onEscape, enabled = true) {
  const entry = useRef({ onEscape, enabled })
  useEffect(() => {
    entry.current = { onEscape, enabled }
  })
  useEffect(() => {
    if (!open) return undefined
    if (stack.length === 0) document.addEventListener('keydown', onKeyDown)
    stack.push(entry)
    return () => {
      const at = stack.indexOf(entry)
      if (at >= 0) stack.splice(at, 1)
      if (stack.length === 0) document.removeEventListener('keydown', onKeyDown)
    }
  }, [open])
}

const FOCUSABLE = [
  'a[href]', 'button:not([disabled])', 'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])', 'textarea:not([disabled])', 'summary', '[tabindex]:not([tabindex="-1"])',
].join(',')

export function focusableIn(root) {
  return Array.from(root?.querySelectorAll(FOCUSABLE) || [])
    .filter((el) => !el.closest('[hidden], [inert]') && getComputedStyle(el).visibility !== 'hidden'
      && getComputedStyle(el).display !== 'none')
}

/** Keep Tab inside `ref` while open, focus it on open and give focus back on close. */
export function useFocusTrap(ref, open, { initialFocus } = {}) {
  useEffect(() => {
    if (!open) return undefined
    const root = ref.current
    if (!root) return undefined
    const previous = document.activeElement
    const first = initialFocus?.current
    if (first) first.focus()
    else if (!root.contains(document.activeElement)) root.focus()

    const onTab = (event) => {
      if (event.key !== 'Tab') return
      const items = focusableIn(root)
      if (items.length === 0) { event.preventDefault(); return }
      const from = items[0]
      const to = items[items.length - 1]
      const active = document.activeElement
      if (event.shiftKey && (active === from || active === root)) {
        event.preventDefault()
        to.focus()
      } else if (!event.shiftKey && active === to) {
        event.preventDefault()
        from.focus()
      }
    }
    root.addEventListener('keydown', onTab)
    return () => {
      root.removeEventListener('keydown', onTab)
      if (previous && previous.isConnected && typeof previous.focus === 'function') previous.focus()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open])
}
