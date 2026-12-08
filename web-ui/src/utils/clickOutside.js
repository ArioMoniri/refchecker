/**
 * Whether a DOM event started inside `element`.
 *
 * Use this in document-level "click outside closes it" listeners instead of
 * `element.contains(event.target)`. React handles the event first and may
 * re-render before the document listener runs. When the click removes its
 * own target (choosing an item closes a list), the target is then detached
 * and `contains` returns false, so the enclosing panel closes on a click
 * made inside it. The event's path is fixed when dispatch starts, so it
 * still includes the element.
 */
export function isEventInside(event, element) {
  if (!element || !event) return false
  const path = typeof event.composedPath === 'function' ? event.composedPath() : null
  if (path && path.length) return path.includes(element)
  return element.contains(event.target)
}
