/**
 * The only place that decides how much glass is drawn.
 *
 * Measurements behind these rules are in docs/DESIGN_SYSTEM.md: bending the
 * page behind a bar costs far more than frosting it, and the cost grows with
 * area. So bending is limited to small, short-lived surfaces.
 */
export const MAX_REFRACT_AREA = 40000

/**
 * @returns {'solid'|'frost'} 'solid' draws a plain opaque surface.
 */
export function glassMode({
  supportsBackdrop = true,
  reducedTransparency = false,
  moreContrast = false,
  desktopLinux = false,
  userChoice = false,
} = {}) {
  if (!supportsBackdrop || reducedTransparency || moreContrast || desktopLinux || userChoice) return 'solid'
  return 'frost'
}

/**
 * Whether a surface may bend what is behind it.
 * @param {{mode: string, kind: 'bar'|'menu'|'dialog'|'control', width?: number, height?: number, moving?: boolean}} surface
 */
export function refracts({ mode, kind, width = 0, height = 0, moving = false }) {
  if (mode !== 'frost') return false
  // Bars sit over the scroller for as long as the page is open.
  if (kind === 'bar' || kind === 'dialog') return false
  if (kind === 'control') return moving
  if (kind === 'menu') return width > 0 && height > 0 && width * height <= MAX_REFRACT_AREA
  return false
}
