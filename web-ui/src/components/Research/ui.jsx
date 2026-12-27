import { useState } from 'react'
import Button from '../common/Button'
import { downloadResearchFile } from '../../utils/api'
import { downloadBlob, filenameFromDisposition } from '../../utils/download'
import { STATUS_LABELS, apiError, formatBytes, formatCount } from './format'

// Small building blocks shared by the research and benchmark views. They use
// the same theme tokens as the Settings and Admin panels.

export function Field({ label, hint, htmlFor, children }) {
  return (
    <div className="space-y-1">
      <label htmlFor={htmlFor} className="block text-xs font-medium" style={{ color: 'var(--color-text-secondary)' }}>
        {label}
      </label>
      {children}
      {hint && (
        <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
          {hint}
        </p>
      )}
    </div>
  )
}

export function Checkbox({ id, label, hint, checked, onChange, disabled }) {
  return (
    <label htmlFor={id} className="flex items-start gap-2 text-sm cursor-pointer" style={{ color: 'var(--color-text-primary)' }}>
      <input
        id={id}
        type="checkbox"
        className="mt-0.5"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span>
        {label}
        {hint && (
          <span className="block text-xs" style={{ color: 'var(--color-text-muted)' }}>
            {hint}
          </span>
        )}
      </span>
    </label>
  )
}

export function SectionTitle({ children, action }) {
  return (
    <div className="flex items-center justify-between gap-2">
      <h3 className="rc-section-title">
        {children}
      </h3>
      {action}
    </div>
  )
}

export function Card({ children, className = '' }) {
  return (
    <div
      className={`rc-card p-4 space-y-3 ${className}`}
    >
      {children}
    </div>
  )
}

export function Stat({ label, value, sub, tone }) {
  return (
    <div
      className="rounded-lg px-3 py-2"
      style={{ backgroundColor: 'var(--color-bg-tertiary)' }}
    >
      <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        {label}
      </div>
      <div className="text-lg font-medium tabular-nums" style={{ color: tone || 'var(--color-text-primary)' }}>
        {value}
      </div>
      {sub && (
        <div className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
          {sub}
        </div>
      )}
    </div>
  )
}

const STATUS_TONES = {
  running: 'var(--color-text-primary)',
  queued: 'var(--color-text-primary)',
  completed: 'var(--color-text-primary)',
  cancelled: 'var(--color-warning)',
  interrupted: 'var(--color-warning)',
  failed: 'var(--color-error)',
  draft: 'var(--color-text-muted)',
}

export function StatusBadge({ status }) {
  const tone = STATUS_TONES[status] || 'var(--color-text-muted)'
  return (
    <span
      className="inline-flex items-center text-xs font-medium whitespace-nowrap"
      style={{ color: tone }}
    >
      {STATUS_LABELS[status] || status || 'Unknown'}
    </span>
  )
}

export function ProgressBar({ completed = 0, total = 0, label }) {
  const pct = total > 0 ? Math.min(100, Math.round((completed / total) * 100)) : 0
  return (
    <div className="space-y-1">
      <div className="flex justify-between text-xs tabular-nums" style={{ color: 'var(--color-text-secondary)' }}>
        <span>{label}</span>
        <span>
          {formatCount(completed)} / {formatCount(total)} ({pct}%)
        </span>
      </div>
      <div className="rc-progress" role="progressbar" aria-label={label || 'Progress'} aria-valuemin={0} aria-valuemax={total || 0} aria-valuenow={completed}>
        <span style={{ transform: `scaleX(${pct / 100})` }} />
      </div>
    </div>
  )
}

export function ErrorText({ children }) {
  if (!children) return null
  return (
    <p className="text-sm" role="alert" style={{ color: 'var(--color-error)' }}>
      {children}
    </p>
  )
}

/** The reminder shown with every research result. */
export function FlagNote({ note }) {
  return (
    <div
      className="rounded-lg px-3 py-2 text-xs"
      style={{
        backgroundColor: 'var(--status-warning-fill)',
        color: 'var(--color-text-primary)',
        border: '1px solid var(--color-warning)',
      }}
    >
      {note || 'Flags are candidates for manual review, not findings.'}
    </div>
  )
}

/** One download button per export file, through the shared blob download. */
export function FileDownloads({ runId, files, labels = {} }) {
  const [busy, setBusy] = useState(null)
  const [error, setError] = useState(null)
  if (!files || files.length === 0) return null

  const download = async (name) => {
    setBusy(name)
    setError(null)
    try {
      const res = await downloadResearchFile(runId, name)
      const filename = filenameFromDisposition(res.headers?.['content-disposition'], name)
      downloadBlob(res.data, filename)
    } catch (e) {
      setError(apiError(e, 'Download failed'))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        {files.map((file) => (
          <Button
            key={file.name}
            variant="outline"
            size="sm"
            loading={busy === file.name}
            disabled={!!busy}
            onClick={() => download(file.name)}
            title={`Download ${file.name}`}
          >
            {labels[file.name] || file.name}
            <span className="ml-1 text-xs" style={{ color: 'var(--color-text-muted)' }}>
              {formatBytes(file.size)}
            </span>
          </Button>
        ))}
      </div>
      <ErrorText>{error}</ErrorText>
    </div>
  )
}
