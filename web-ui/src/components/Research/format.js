import { errorText } from '../../utils/errorText'

// Formatting helpers shared by the research and benchmark views.

export const ACTIVE_STATUSES = new Set(['queued', 'running'])

export const STATUS_LABELS = {
  draft: 'Not started',
  queued: 'Queued',
  running: 'Running',
  completed: 'Completed',
  cancelled: 'Stopped',
  failed: 'Failed',
  interrupted: 'Interrupted',
}

export const isActive = (run) => !!run && ACTIVE_STATUSES.has(run.status)

/** 0.1234 -> "12.3%"; null/undefined -> "—". */
export function formatPercent(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return `${(Number(value) * 100).toFixed(digits)}%`
}

/** [low, high] -> "8.1–17.9%"; missing -> "". */
export function formatInterval(low, high, digits = 1) {
  if (low === null || low === undefined || high === null || high === undefined) return ''
  return `${(low * 100).toFixed(digits)}–${(high * 100).toFixed(digits)}%`
}

/** A kappa / agreement value to 3 places, or "—". */
export function formatStat(value, digits = 3) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  return Number(value).toFixed(digits)
}

export function formatCount(value) {
  return typeof value === 'number' ? value.toLocaleString() : '0'
}

export function formatBytes(size) {
  if (typeof size !== 'number') return ''
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(Number(seconds))) return ''
  const s = Math.max(0, Math.round(Number(seconds)))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60}s`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

/** Unix seconds -> local date/time. */
export function formatTimestamp(ts) {
  if (!ts) return ''
  const date = new Date(Number(ts) * 1000)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString()
}

/** The message to show for a failed request. */
export function apiError(error, fallback = 'Request failed') {
  const detail = error?.response?.data?.detail
  if (Array.isArray(detail)) return detail.map((d) => d?.msg || String(d)).join('; ')
  return error ? errorText(error) : fallback
}

/** Split pasted identifiers into non-empty, non-comment lines. */
export function countIdentifiers(text) {
  return (text || '')
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line && !line.startsWith('#')).length
}
