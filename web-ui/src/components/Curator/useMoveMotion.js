import { useCallback, useLayoutEffect, useRef } from 'react'

const reduced = () => !!window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches

/**
 * Slides list items from their old place when the user reorders them, so it is
 * clear which one moved. Call the returned function just before the reorder.
 * Also gives focus back to the control used: moving a DOM node drops it.
 * Items are matched by their `data-move-id`.
 */
export function useMoveMotion() {
  const list = useRef(null)
  const before = useRef(null)
  const capture = useCallback(() => {
    const items = Array.from(list.current?.children || [])
    before.current = { tops: new Map(items.map((el) => [el.dataset.moveId, el.getBoundingClientRect().top])), focused: document.activeElement }
  }, [])

  useLayoutEffect(() => {
    if (!before.current) return
    const { tops, focused } = before.current
    before.current = null
    if (list.current.contains(focused) && (focused.disabled || document.activeElement !== focused)) {
      // At either end the pressed button is disabled; its neighbour in the same item takes over.
      const target = focused.disabled ? focused.closest('[data-move-id]').querySelector('button:not([disabled])') : focused
      target?.focus({ preventScroll: true })
    }
    if (reduced()) return
    const styles = getComputedStyle(list.current)
    const easing = styles.getPropertyValue('--ease').trim() || 'ease-out'
    const duration = parseFloat(styles.getPropertyValue('--dur-2')) || 160
    Array.from(list.current.children).forEach((el) => {
      const from = tops.get(el.dataset.moveId)
      const offset = from === undefined ? 0 : from - el.getBoundingClientRect().top
      // The item being moved passes over the one it swaps with.
      const zIndex = el.contains(focused) ? 1 : 0
      if (offset) el.animate?.([{ transform: `translateY(${offset}px)`, zIndex }, { transform: 'none', zIndex }], { duration, easing })
    })
  })
  return [list, capture]
}
