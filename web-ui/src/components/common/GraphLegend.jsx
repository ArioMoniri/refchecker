import { VERDICTS } from '../../utils/verdicts'
import { isHollowMark, nodePath } from '../../utils/graphMarks'

const KEYS = ['verified', 'warning', 'error', 'unverified', 'hallucination']

/** What the node shapes and colours of a reference graph mean. */
export default function GraphLegend({ className = '' }) {
  return KEYS.map((key) => (
    <span key={key} className={`inline-flex items-center gap-1.5 ${className}`}>
      <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
        <path
          d={nodePath(key, 6, 6, 4)}
          fill={isHollowMark(key) ? 'none' : VERDICTS[key].color}
          stroke={VERDICTS[key].color}
          strokeWidth="1.5"
        />
      </svg>
      {VERDICTS[key].label}
    </span>
  ))
}
