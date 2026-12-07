import { useCallback, useEffect, useState } from 'react'
import * as api from '../../utils/api'
import { openExternal } from '../../utils/tauriBridge'
import { buildCrashIssueUrl, crashReportToText } from '../../utils/crashReporter'

const primary = { color: 'var(--color-text-primary)' }
const muted = { color: 'var(--color-text-secondary)' }
const secondaryBtn = {
  backgroundColor: 'var(--color-bg-primary)',
  borderColor: 'var(--color-border)',
  color: 'var(--color-text-primary)',
}
const btnClass = 'px-2.5 py-1 rounded-lg text-xs font-medium border'

function formatWhen(iso) {
  if (!iso) return '—'
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return iso
    return d.toLocaleString()
  } catch {
    return iso
  }
}

function downloadJson(report) {
  const blob = new Blob([crashReportToText(report)], { type: 'application/json' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `refchecker-crash-${report?.id || 'report'}.json`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

/**
 * Settings → General → Crash reports. Lists the local crash reports saved by
 * the shared crash reporter (CLI, backend, web UI, desktop shell) with View /
 * Copy / Download / Delete, and a "Report on GitHub" button that opens a
 * prefilled new-issue page after copying the report — the user reviews and
 * pastes it themselves. Nothing is uploaded automatically.
 */
export default function CrashReportsSection() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(false)
  const [viewing, setViewing] = useState(null) // full report object
  const [flash, setFlash] = useState(null)     // { id, text }

  const refresh = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const res = await api.getCrashReports()
      setData(res.data)
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || 'Could not load crash reports.')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { refresh() }, [refresh])

  const show = (id, text) => {
    setFlash({ id, text })
    setTimeout(() => setFlash((f) => (f && f.id === id && f.text === text ? null : f)), 1800)
  }

  const fetchReport = async (id) => {
    if (viewing && viewing.id === id) return viewing
    const res = await api.getCrashReport(id)
    return res.data
  }

  const handleView = async (id) => {
    if (viewing && viewing.id === id) { setViewing(null); return }
    try { setViewing(await fetchReport(id)) } catch { show(id, 'Could not load') }
  }

  const handleCopy = async (id) => {
    try {
      const report = await fetchReport(id)
      await navigator.clipboard.writeText(crashReportToText(report))
      show(id, '✓ Copied')
    } catch { show(id, 'Copy failed') }
  }

  const handleDownload = async (id) => {
    try { downloadJson(await fetchReport(id)) } catch { show(id, 'Download failed') }
  }

  const handleDelete = async (id) => {
    try {
      await api.deleteCrashReport(id)
      if (viewing && viewing.id === id) setViewing(null)
      await refresh()
    } catch { show(id, 'Delete failed') }
  }

  const handleDeleteAll = async () => {
    if (typeof window !== 'undefined' && window.confirm && !window.confirm('Delete all saved crash reports?')) return
    try {
      await api.deleteAllCrashReports()
      setViewing(null)
      await refresh()
    } catch (err) {
      setError(err?.response?.data?.detail || err?.message || 'Delete failed.')
    }
  }

  const handleReport = async (id) => {
    try {
      const report = await fetchReport(id)
      try {
        await navigator.clipboard.writeText(crashReportToText(report))
        show(id, '✓ Report copied — review it, then paste it into the issue')
      } catch {
        show(id, 'Copy the report first, then paste it into the issue')
      }
      openExternal(buildCrashIssueUrl(data?.issue_repo, report))
    } catch { show(id, 'Could not load') }
  }

  const reports = data?.reports || []

  return (
    <div className="py-3 border-t" style={{ borderColor: 'var(--color-border)' }} data-testid="crash-reports-section">
      <div className="mb-2 flex items-start justify-between gap-3">
        <div>
          <div className="font-medium" style={primary}>Crash reports</div>
          <div className="text-sm mt-0.5" style={muted}>
            When RefChecker crashes it saves a redacted report on this computer
            {data?.directory ? <> in <code className="text-xs">{data.directory}</code></> : null}.
            API keys, tokens, email addresses and your home folder are removed; paper contents are never included.
            Nothing is sent anywhere — use “Report on GitHub” to file one yourself.
          </div>
          {data && data.enabled === false && (
            <div className="text-xs mt-1" style={{ color: 'var(--color-warning, #f59e0b)' }}>
              Recording is turned off (REFCHECKER_NO_CRASH_REPORTS is set).
            </div>
          )}
        </div>
        <div className="flex gap-2 shrink-0">
          <button type="button" onClick={refresh} disabled={loading} className={btnClass} style={{ ...secondaryBtn, opacity: loading ? 0.6 : 1 }}>
            {loading ? 'Loading…' : 'Refresh'}
          </button>
          <button type="button" onClick={handleDeleteAll} disabled={!reports.length} className={btnClass}
            style={{ ...secondaryBtn, color: 'var(--color-error, #ef4444)', opacity: reports.length ? 1 : 0.5 }}>
            Delete all
          </button>
        </div>
      </div>

      {error && <div className="text-xs mb-2" style={{ color: 'var(--color-error, #ef4444)' }}>{error}</div>}

      {!error && data && reports.length === 0 && (
        <div className="text-sm" style={muted}>No crash reports saved.</div>
      )}

      {reports.length > 0 && (
        <ul className="space-y-2">
          {reports.map((r) => (
            <li key={r.id} className="rounded-lg border p-2" style={{ borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-primary)' }}
              data-testid="crash-report-row">
              <div className="flex flex-wrap items-baseline gap-x-2 text-xs" style={muted}>
                <span>{formatWhen(r.last_seen || r.timestamp)}</span>
                <span className="px-1.5 rounded border" style={{ borderColor: 'var(--color-border)' }}>{r.source || '?'}</span>
                {r.count > 1 && <span title="Times this crash repeated within an hour">×{r.count}</span>}
                {r.refchecker_version && <span>v{r.refchecker_version}</span>}
              </div>
              <div className="text-sm mt-0.5 break-words" style={primary}>
                <span className="font-medium">{r.exception_type || 'Error'}</span>
                {r.message ? `: ${String(r.message).split('\n')[0].slice(0, 200)}` : ''}
              </div>
              <div className="flex flex-wrap gap-1.5 mt-2 items-center">
                <button type="button" className={btnClass} style={secondaryBtn} onClick={() => handleView(r.id)}>
                  {viewing && viewing.id === r.id ? 'Hide' : 'View'}
                </button>
                <button type="button" className={btnClass} style={secondaryBtn} onClick={() => handleCopy(r.id)}>Copy</button>
                <button type="button" className={btnClass} style={secondaryBtn} onClick={() => handleDownload(r.id)}>Download JSON</button>
                <button type="button" className={btnClass} style={secondaryBtn} onClick={() => handleReport(r.id)}
                  title="Copies the report and opens a prefilled GitHub issue. Review the report before pasting it.">
                  Report on GitHub
                </button>
                <button type="button" className={btnClass} style={{ ...secondaryBtn, color: 'var(--color-error, #ef4444)' }} onClick={() => handleDelete(r.id)}>
                  Delete
                </button>
                {flash && flash.id === r.id && <span className="text-xs" style={muted}>{flash.text}</span>}
              </div>
              {viewing && viewing.id === r.id && (
                <pre className="text-[11px] p-2 mt-2 rounded overflow-auto" data-testid="crash-report-json"
                  style={{ backgroundColor: 'var(--color-bg-secondary)', color: 'var(--color-text-secondary)', maxHeight: '300px', border: '1px solid var(--color-border)' }}>
                  {crashReportToText(viewing)}
                </pre>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
