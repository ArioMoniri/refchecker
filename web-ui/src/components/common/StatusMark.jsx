import { useState } from 'react'
import { getVerdict, verdictKey } from '../../utils/verdicts'

/*
 * One silhouette per verdict, so each can be told apart without colour:
 * disc + check, triangle + bang, octagon + bang, rounded square + cross,
 * bulb, disc + question mark, dashed ring + bar, ring + clock hands, arc.
 */
const cut = { stroke: 'var(--color-on-status)', strokeWidth: 2.4, strokeLinecap: 'round', strokeLinejoin: 'round' }

const GLYPHS = {
  verified: (c) => (
    <>
      <circle cx="12" cy="12" r="10" fill={c} />
      <path d="M7.8 12.4l2.9 2.9 5.6-6.2" {...cut} />
    </>
  ),
  error: (c) => (
    <>
      <rect x="2.5" y="2.5" width="19" height="19" rx="5" fill={c} />
      <path d="M8.2 8.2l7.6 7.6M15.8 8.2l-7.6 7.6" {...cut} />
    </>
  ),
  warning: (c) => (
    <>
      <path d="M12 2.6L1.8 20.6h20.4z" fill={c} stroke={c} strokeWidth="2" strokeLinejoin="round" />
      <path d="M12 9v5" {...cut} />
      <circle cx="12" cy="17.4" r="1.4" fill="var(--color-on-status)" />
    </>
  ),
  suggestion: (c) => (
    <>
      <path d="M12 1.8a7.4 7.4 0 00-4.5 13.3c.6.5 1 1.2 1 2v.4h7v-.4c0-.8.4-1.5 1-2A7.4 7.4 0 0012 1.8z" fill={c} />
      <path d="M9 20h6M10.4 22.6h3.2" stroke={c} strokeWidth="2" strokeLinecap="round" />
    </>
  ),
  hallucination: (c) => (
    <>
      <path d="M7.9 2h8.2L22 7.9v8.2L16.1 22H7.9L2 16.1V7.9z" fill={c} />
      <path d="M12 6.6v6.4" {...cut} />
      <circle cx="12" cy="16.9" r="1.5" fill="var(--color-on-status)" />
    </>
  ),
  unverified: (c) => (
    <>
      <circle cx="12" cy="12" r="10" fill={c} />
      <path d="M9.1 9.3a3 3 0 015.9.7c0 2-3 2.4-3 4.1" {...cut} strokeWidth="2.1" />
      <circle cx="12" cy="17.3" r="1.35" fill="var(--color-on-status)" />
    </>
  ),
  unchecked: (c) => (
    <>
      <circle cx="12" cy="12" r="9.2" stroke={c} strokeWidth="2" strokeDasharray="3.6 3.6" />
      <path d="M8 12h8" stroke={c} strokeWidth="2.2" strokeLinecap="round" />
    </>
  ),
  pending: (c) => (
    <>
      <circle cx="12" cy="12" r="9.2" stroke={c} strokeWidth="2" />
      <path d="M12 7v5l3 2" stroke={c} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
    </>
  ),
  checking: (c) => (
    <>
      <circle cx="12" cy="12" r="9.2" stroke={c} strokeWidth="2.4" opacity="0.25" />
      <path d="M21.2 12A9.2 9.2 0 0012 2.8" stroke={c} strokeWidth="2.4" strokeLinecap="round" />
    </>
  ),
  unknown: (c) => (
    <circle cx="12" cy="12" r="9.2" stroke={c} strokeWidth="2" />
  ),
}

/**
 * The mark for a reference's verdict.
 *
 * Pass `decorative` when the verdict is written next to the mark; otherwise it
 * is exposed as an image named after the verdict (or `label`).
 */
export default function StatusMark({ status, size = 16, label, decorative = false, className = '', style }) {
  const key = verdictKey(status)
  const verdict = getVerdict(key)
  // Only a mark that turns from "checking" into a verdict is animated.
  const [shown, setShown] = useState({ key, arrived: false })
  if (shown.key !== key) setShown({ key, arrived: shown.key === 'checking' })
  const name = label || verdict.hint || verdict.label
  const a11y = decorative ? { 'aria-hidden': 'true' } : { role: 'img', 'aria-label': name }
  return (
    <span
      className={`rc-status-mark ${className}`.trim()}
      data-status={key}
      title={decorative ? undefined : name}
      style={{ width: size, height: size, ...style }}
      {...a11y}
    >
      <svg
        width={size}
        height={size}
        viewBox="0 0 24 24"
        fill="none"
        aria-hidden="true"
        className={key === 'checking' ? 'animate-spin' : shown.arrived ? 'rc-mark-settle' : undefined}
      >
        {GLYPHS[key](verdict.color)}
      </svg>
    </span>
  )
}
