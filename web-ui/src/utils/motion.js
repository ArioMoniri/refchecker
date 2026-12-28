/**
 * Motion for the code that CSS cannot reach. The values mirror the tokens in
 * index.css (src/test/motion.test.js compares them); docs/DESIGN_SYSTEM.md has
 * the rules.
 */
export const DURATION = { press: 140, move: 200, panel: 320, signal: 1600 }

export function prefersReducedMotion() {
  return typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches
}

/** Browsers do not apply the system setting to `behavior: 'smooth'` themselves. */
export function scrollBehavior() {
  return prefersReducedMotion() ? 'auto' : 'smooth'
}

/** Length of a camera move in a graph: a cut under reduced motion. */
export function cameraMs(ms) {
  return prefersReducedMotion() ? 0 : ms
}

const flashing = new WeakMap()

/** Ring an element once, to show where a jump landed. Repeating it starts over. */
export function flash(el) {
  if (!el) return
  clearTimeout(flashing.get(el))
  el.classList.remove('rc-flash')
  void el.offsetWidth // restart the animation
  el.classList.add('rc-flash')
  flashing.set(el, setTimeout(() => el.classList.remove('rc-flash'), DURATION.signal))
}

/**
 * Bring an element to the middle of its scroller, then ring it.
 *
 * Rows off screen are laid out at an estimated height, so the first scroll can
 * land short. It is corrected once the scroll has ended, not at a guessed time:
 * correcting a long scroll halfway would show as a jump. If the user takes over
 * in between, the page is theirs and nothing is corrected. The ring waits for
 * the landing too; started earlier, it would fade while the page still moves.
 */
export function jumpTo(el) {
  const calm = prefersReducedMotion()
  const from = el.getBoundingClientRect().top
  const takeOver = ['wheel', 'touchmove', 'pointerdown', 'keydown']
  const land = () => {
    clearTimeout(started)
    clearTimeout(limit)
    document.removeEventListener('scrollend', settle, true)
    takeOver.forEach((type) => window.removeEventListener(type, land, true))
    if (el.isConnected) flash(el)
  }
  const settle = () => {
    if (el.isConnected) el.scrollIntoView({ block: 'center' })
    land()
  }
  el.scrollIntoView({ behavior: calm ? 'auto' : 'smooth', block: 'center' })
  // Already in place, or an instant jump: there is no scroll to wait for.
  const started = setTimeout(() => {
    if (calm || Math.abs(el.getBoundingClientRect().top - from) < 1) settle()
  }, 80)
  // For engines without `scrollend`.
  const limit = setTimeout(settle, 1500)
  if (!calm) document.addEventListener('scrollend', settle, true)
  takeOver.forEach((type) => window.addEventListener(type, land, { capture: true, passive: true }))
}
