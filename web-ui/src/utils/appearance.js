import { glassMode } from '../components/common/glassPolicy'
import { isTauri } from './tauriBridge'

/**
 * Theme and transparency, written to <html> so CSS and glisse agree.
 *
 * glisse reads `data-theme` and falls back to the system setting, while the
 * app's own tokens use the `dark` class: the two must always be set together,
 * or a forced theme gets glass of the opposite one. index.html does the same
 * before first paint.
 */
export const THEME_KEY = 'refchecker-theme'
export const REDUCE_TRANSPARENCY_KEY = 'refchecker-reduce-transparency'

const media = (query) => (typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(query) : null)

export function resolveTheme(theme) {
  if (theme === 'dark' || theme === 'light') return theme
  return media('(prefers-color-scheme: dark)')?.matches ? 'dark' : 'light'
}

export function applyTheme(theme) {
  const actual = resolveTheme(theme)
  const root = document.documentElement
  root.classList.toggle('dark', actual === 'dark')
  root.setAttribute('data-theme', actual)
  return actual
}

// Holds the choice for this session when storage is blocked (private mode).
let sessionChoice = null

export function getReduceTransparency() {
  if (sessionChoice !== null) return sessionChoice
  try { return localStorage.getItem(REDUCE_TRANSPARENCY_KEY) === '1' } catch { return false }
}

function supportsBackdrop() {
  const supports = typeof CSS !== 'undefined' && CSS.supports
  if (!supports) return false
  return CSS.supports('backdrop-filter', 'blur(1px)') || CSS.supports('-webkit-backdrop-filter', 'blur(1px)')
}

export function currentGlassMode() {
  return glassMode({
    supportsBackdrop: supportsBackdrop(),
    reducedTransparency: !!media('(prefers-reduced-transparency: reduce)')?.matches,
    moreContrast: !!media('(prefers-contrast: more)')?.matches,
    // WebKitGTK composites backdrop filters differently from driver to driver.
    desktopLinux: isTauri() && /Linux/.test(navigator.userAgent) && !/Android/.test(navigator.userAgent),
    userChoice: getReduceTransparency(),
  })
}

export function applyGlassMode() {
  const mode = currentGlassMode()
  const root = document.documentElement
  if (mode === 'solid') root.setAttribute('data-glass', 'solid')
  else root.removeAttribute('data-glass')
  // Bending is opt-in per surface; see glassPolicy.js.
  root.setAttribute('data-glisse-refraction', 'off')
  return mode
}

export function setReduceTransparency(on) {
  sessionChoice = !!on
  try { localStorage.setItem(REDUCE_TRANSPARENCY_KEY, on ? '1' : '0') } catch { /* kept in sessionChoice */ }
  return applyGlassMode()
}
