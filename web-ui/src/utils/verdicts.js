/**
 * The one map from a reference's effective status to how it is shown.
 *
 * Every surface that names a verdict (card, summary, history, batch,
 * corrections, admin, share) reads it from here, so the same verdict never has
 * two words, two marks or two colours. The status itself always comes from
 * `getEffectiveReferenceStatus`; this file only describes it.
 */
export const VERDICTS = Object.freeze({
  hallucination: {
    label: 'Likely hallucinated',
    color: 'var(--color-hallucination)',
    bg: 'var(--color-hallucination-bg)',
    flagged: true,
  },
  error: {
    label: 'Error',
    color: 'var(--color-error)',
    bg: 'var(--color-error-bg)',
    flagged: true,
  },
  warning: {
    label: 'Warning',
    color: 'var(--color-warning)',
    bg: 'var(--color-warning-bg)',
    flagged: true,
  },
  suggestion: {
    label: 'Suggestion',
    color: 'var(--color-suggestion)',
    bg: 'var(--color-suggestion-bg)',
    flagged: true,
  },
  unverified: {
    label: 'Unverified',
    color: 'var(--color-text-muted)',
    bg: 'var(--color-bg-tertiary)',
  },
  verified: {
    label: 'Verified',
    color: 'var(--color-success)',
    bg: 'var(--color-success-bg)',
  },
  unchecked: {
    label: 'Not checked',
    hint: 'Not checked (check cancelled or timed out)',
    color: 'var(--color-text-muted)',
    bg: 'transparent',
  },
  checking: {
    label: 'Checking',
    hint: 'Checking...',
    color: 'var(--color-text-secondary)',
    bg: 'transparent',
  },
  pending: {
    label: 'Waiting',
    hint: 'Waiting in queue',
    color: 'var(--color-text-muted)',
    bg: 'transparent',
  },
  // Never let a status this version does not know look like a pass.
  unknown: {
    label: 'Unknown',
    color: 'var(--color-text-muted)',
    bg: 'transparent',
  },
})

const ALIASES = Object.freeze({ hallucinated: 'hallucination' })

/** Canonical verdict key for a status; anything unrecognised is 'unknown'. */
export function verdictKey(status) {
  const key = String(status || '').trim().toLowerCase()
  const resolved = ALIASES[key] || key
  return Object.prototype.hasOwnProperty.call(VERDICTS, resolved) ? resolved : 'unknown'
}

export function getVerdict(status) {
  return VERDICTS[verdictKey(status)]
}
