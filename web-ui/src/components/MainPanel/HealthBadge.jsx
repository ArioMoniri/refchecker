import { useMemo } from 'react'
import { applyStyleToReference } from '../../utils/styleIssues'
import { useStyleStore } from '../../stores/useStyleStore'
import { buildReferenceSummary } from '../../utils/referenceStatus'

/**
 * Minimal "Citation health" chip. Live — recomputes on every edit because
 * it's derived from the current `references` prop. Pure CSS, matches the
 * app theme; intentionally NOT an SVG (user feedback: "minimalistic
 * design not svg"). Hover for the per-status breakdown.
 *
 * Style-aware: when the active citation style would suppress some
 * issues (style-conforming author count, NLM venue abbreviations,
 * cosmetic-only differences), those issues are excluded from the
 * error/warning counts so the score moves when the user flips the
 * dropdown. Matches what the Corrections view shows.
 */

function computeScore(references, style) {
  const list = Array.isArray(references) ? references : []
  if (list.length === 0) return { score: null, total: 0 }

  // R48 / R16: the badge MUST count from the one canonical, style-aware summary
  // (buildReferenceSummary) — the SAME source StatsSection's report card and the
  // backend export consume — so the badge, the report card and the exported file
  // can never disagree. Style-filter each ref's issues first (a style-suppressed
  // venue/author warning reads as "verified", not "warning"), then let
  // buildReferenceSummary bucket them with the shared getEffectiveReferenceStatus
  // precedence (a ref with both an error and a warning is an error ref only;
  // unverified-only and hallucinated refs are excluded from errors/warnings).
  const styleFiltered = list.map(r => applyStyleToReference(r, style))
  const refSummary = buildReferenceSummary({ references: styleFiltered, isComplete: true }).references
  // verified already folds suggestion-only refs in (matches the "Verified" chip).
  const verified = refSummary.verified
  const halluc = refSummary.hallucinated
  const errors = refSummary.errors
  const warnings = refSummary.warnings
  // References without a result are neither good nor bad: they are not scored.
  const skipped = refSummary.withoutResult
  const notPublic = refSummary.notPublic
  const total = list.length - skipped - notPublic
  if (total === 0) return { score: null, total: 0, skipped, notPublic }

  // Score weights: verified contributes 70, clean contributes 30 — sums
  // to 100 when every ref is verified + clean (was 70+25=95, capping
  // the badge at 95% even with zero issues). Warnings shave up to 5
  // off, hallucinations get a steeper penalty. Formula + the clean-ratio
  // clamp are kept identical to backend/export.compute_health so the in-app
  // badge and the exported badge produce the same %.
  const verifyRatio = verified / total
  const cleanRatio = Math.max(0, (total - errors - halluc) / total)
  const raw = verifyRatio * 70 + cleanRatio * 30 - (warnings / total) * 5
  const penalty = halluc > 0 ? Math.min(20, 8 + halluc * 4) : 0
  const score = Math.max(0, Math.min(100, Math.round(raw - penalty)))
  return { score, total, skipped, notPublic, verified, halluc, errors, warnings }
}

// Neutral until the score is poor: a high score must not read as a pass while
// errors or likely hallucinations are listed beside it.
function colorFor(score) {
  if (score == null) return 'var(--color-text-muted)'
  if (score >= 70) return 'var(--color-text-primary)'
  if (score >= 50) return 'var(--color-warning)'
  return 'var(--color-error)'
}

export default function HealthBadge({ references }) {
  const activeFormat = useStyleStore(s => s.format)
  const stats = useMemo(() => computeScore(references, activeFormat), [references, activeFormat])
  const color = colorFor(stats.score)

  const tooltip = stats.total === 0
    ? (stats.notPublic ? 'No reference here can be checked in databases' : 'No references checked yet')
    : `${stats.verified || 0} verified · ${stats.warnings || 0} warning${stats.warnings === 1 ? '' : 's'} · ${stats.errors || 0} error${stats.errors === 1 ? '' : 's'}${stats.halluc ? ` · ${stats.halluc} likely hallucinated` : ''} · ${stats.total} total${stats.skipped ? ` · ${stats.skipped} without a result, not scored` : ''}${stats.notPublic ? ` · ${stats.notPublic} not public, left out` : ''}`

  return (
    <span
      title={tooltip}
      aria-label={stats.score == null ? 'Citation health: not available' : `Citation health ${stats.score}%. ${tooltip}`}
      role="img"
      className="inline-flex items-baseline gap-1 text-xs tabular-nums"
      style={{ color: 'var(--color-text-secondary)' }}
    >
      <span>Citation health</span>
      {/* No em dash for "none": it could read as a value. */}
      {/* The new value fades in. It does not count up: the numbers on the way
          there would be scores nobody computed. */}
      <span key={stats.score} className="rc-fade-in" style={{ color, fontWeight: 500 }}>{stats.score == null ? 'not available' : `${stats.score}%`}</span>
    </span>
  )
}
