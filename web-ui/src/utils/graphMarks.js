import { verdictKey } from './verdicts'

const HOLLOW = new Set(['unverified', 'unchecked', 'pending', 'checking', 'unknown'])

/** True when the node is drawn as an outline: nothing confirmed or refuted it. */
export const isHollowMark = (status) => HOLLOW.has(verdictKey(status))

/**
 * SVG path of a graph node, centred on (x, y). The full status marks do not
 * survive at 8 px, so nodes keep the outline only: disc, square (error),
 * triangle (warning), diamond (likely hallucinated), ring (no verdict).
 */
export function nodePath(status, x, y, r) {
  switch (verdictKey(status)) {
    case 'error': {
      const s = r * 0.92
      return `M${x - s} ${y - s}h${2 * s}v${2 * s}h${-2 * s}z`
    }
    case 'warning':
      return `M${x} ${y - 1.2 * r}L${x + 1.15 * r} ${y + 0.85 * r}H${x - 1.15 * r}z`
    case 'hallucination':
      return `M${x} ${y - 1.3 * r}L${x + 1.3 * r} ${y}L${x} ${y + 1.3 * r}L${x - 1.3 * r} ${y}z`
    default:
      return `M${x - r} ${y}a${r} ${r} 0 1 0 ${2 * r} 0a${r} ${r} 0 1 0 ${-2 * r} 0z`
  }
}
