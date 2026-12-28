/**
 * A thin progress bar.
 *
 * `value` is a measured share from 0 to 1. Leave it out when the work is
 * running but nobody knows how far it is: the bar then sweeps instead of
 * standing at a made-up position.
 */
export default function ProgressTrack({ value = null, label, className = '' }) {
  const known = typeof value === 'number' && Number.isFinite(value)
  const share = known ? Math.min(1, Math.max(0, value)) : null
  return (
    <div
      className={`rc-progress ${known ? '' : 'rc-progress-busy'} ${className}`.trim()}
      role="progressbar"
      aria-label={label}
      aria-valuemin={known ? 0 : undefined}
      aria-valuemax={known ? 100 : undefined}
      aria-valuenow={known ? Math.round(share * 100) : undefined}
    >
      <span style={known ? { transform: `scaleX(${share})` } : undefined} />
    </div>
  )
}
