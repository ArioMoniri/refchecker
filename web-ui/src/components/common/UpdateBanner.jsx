import { useCallback, useEffect, useState } from 'react'
import Button from './Button'
import Markdown from './Markdown'
import * as api from '../../utils/api'
import { getAppVersion, invokeTauri, isTauri, openExternal } from '../../utils/tauriBridge'

/**
 * "A new RefChecker release is available" banner, shown at the top of the app.
 *
 * Two sources, one UI:
 *  - Desktop (Tauri): the signed Tauri updater manifest (`plugin:updater|check`)
 *    supplies version / date / body (release notes). "Update and restart"
 *    downloads + installs with a progress readout, then relaunches. The Rust
 *    side no longer installs silently, so this banner is the single prompt.
 *  - Web (server): GET /api/update — the shared Python update check
 *    (refchecker.utils.update_check) — supplies the release + notes, and the
 *    banner shows the upgrade command for the detected deployment
 *    (pip / docker, or both when unknown).
 *
 * Release notes are rendered with the in-house <Markdown> component, which only
 * builds React elements from parsed tokens (no dangerouslySetInnerHTML), so
 * any HTML in the notes is shown as inert text.
 *
 * "Dismiss" remembers the dismissed version in localStorage; the banner comes
 * back only for a different (newer) version.
 */

const DISMISS_KEY = 'refchecker.updateBanner.dismissedVersion'
const DEFAULT_RELEASES_URL = 'https://github.com/markrussinovich/refchecker/releases'
const DESKTOP_RELEASES_URL = `${DEFAULT_RELEASES_URL}/tag/desktop-latest`

function stripV(v) {
  return String(v || '').replace(/^v/i, '')
}

function formatDate(value) {
  if (!value) return ''
  const s = String(value)
  const d = new Date(s)
  if (Number.isNaN(d.getTime())) return s.slice(0, 10)
  return d.toISOString().slice(0, 10)
}

function readDismissed() {
  try { return window.localStorage?.getItem(DISMISS_KEY) || null } catch { return null }
}

function writeDismissed(version) {
  try { window.localStorage?.setItem(DISMISS_KEY, version) } catch { /* storage unavailable: dismissal is session-only */ }
}

async function loadDesktopUpdate() {
  const update = await invokeTauri('plugin:updater|check')
  if (!update || update.available === false || !update.version) return null
  const current = update.currentVersion || update.current_version || (await getAppVersion()) || ''
  if (current && stripV(current) === stripV(update.version)) return null
  return {
    kind: 'desktop',
    rid: update.rid,
    latest: stripV(update.version),
    current: stripV(current),
    publishedAt: update.date || null,
    notes: update.body || '',
    url: DESKTOP_RELEASES_URL,
  }
}

async function loadServerUpdate() {
  const res = await api.getUpdateInfo()
  const d = res?.data
  if (!d || !d.update_available || !d.latest) return null
  return {
    kind: 'server',
    latest: stripV(d.latest),
    current: stripV(d.current),
    publishedAt: d.published_at || null,
    notes: d.notes_markdown || '',
    url: d.url || DEFAULT_RELEASES_URL,
    upgradeCommands: Array.isArray(d.upgrade_commands) && d.upgrade_commands.length
      ? d.upgrade_commands
      : ['pip install -U academic-refchecker', 'docker pull ghcr.io/markrussinovich/refchecker:latest'],
  }
}

export default function UpdateBanner() {
  const [info, setInfo] = useState(null)
  const [dismissed, setDismissed] = useState(() => readDismissed())
  const [notesOpen, setNotesOpen] = useState(false)
  const [install, setInstall] = useState(null) // { phase, downloaded, total, error }

  useEffect(() => {
    let cancelled = false
    const load = isTauri() ? loadDesktopUpdate : loadServerUpdate
    load()
      .then((r) => { if (!cancelled) setInfo(r) })
      .catch(() => { /* update checks are advisory; stay silent on failure */ })
    return () => { cancelled = true }
  }, [])

  const handleDismiss = useCallback(() => {
    if (!info) return
    writeDismissed(info.latest)
    setDismissed(info.latest)
  }, [info])

  const handleInstall = useCallback(async () => {
    if (!info || info.kind !== 'desktop') return
    setInstall({ phase: 'downloading', downloaded: 0, total: null, error: null })
    try {
      const { Channel } = await import('@tauri-apps/api/core')
      const channel = new Channel()
      let downloaded = 0
      channel.onmessage = (ev) => {
        if (!ev) return
        if (ev.event === 'Started') {
          setInstall((s) => ({ ...s, total: ev.data?.contentLength ?? null }))
        } else if (ev.event === 'Progress') {
          downloaded += ev.data?.chunkLength || 0
          setInstall((s) => ({ ...s, downloaded }))
        } else if (ev.event === 'Finished') {
          setInstall((s) => ({ ...s, phase: 'installing' }))
        }
      }
      await invokeTauri('plugin:updater|download_and_install', { rid: info.rid, onEvent: channel })
      setInstall((s) => ({ ...s, phase: 'restarting' }))
      await invokeTauri('plugin:process|restart')
    } catch (err) {
      const msg = (err && (err.message || String(err))) || 'Update failed.'
      setInstall({ phase: 'error', downloaded: 0, total: null, error: msg })
    }
  }, [info])

  if (!info || (dismissed && stripV(dismissed) === info.latest)) return null

  const date = formatDate(info.publishedAt)
  const busy = install && install.phase !== 'error'
  let progressText = null
  if (install) {
    if (install.phase === 'downloading') {
      progressText = install.total
        ? `Downloading… ${Math.min(100, Math.round((install.downloaded / install.total) * 100))}%`
        : 'Downloading…'
    } else if (install.phase === 'installing') progressText = 'Installing…'
    else if (install.phase === 'restarting') progressText = 'Restarting…'
    else if (install.phase === 'error') progressText = `Update failed: ${install.error}`
  }

  return (
    <div
      role="status"
      aria-label="Update available"
      data-testid="update-banner"
      className="px-4 lg:px-6 py-2 border-b text-sm"
      style={{
        backgroundColor: 'var(--color-bg-tertiary)',
        borderColor: 'var(--color-border)',
        color: 'var(--color-text-primary)',
      }}
    >
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-2 flex-wrap">
          <span className="font-medium">
            RefChecker v{info.latest} is available
          </span>
          <span style={{ color: 'var(--color-text-secondary)' }}>
            (you have v{info.current || '?'}){date ? ` · released ${date}` : ''}
          </span>
          <button
            type="button"
            onClick={() => setNotesOpen((o) => !o)}
            aria-expanded={notesOpen}
            className="underline"
            style={{ color: 'var(--color-accent, #3b82f6)' }}
          >
            {notesOpen ? "Hide what's new" : "What's new"}
          </button>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {progressText && (
            <span
              data-testid="update-progress"
              style={{ color: install?.phase === 'error' ? 'var(--color-error, #ef4444)' : 'var(--color-text-secondary)' }}
            >
              {progressText}
            </span>
          )}
          {info.kind === 'desktop' && (
            <Button size="sm" onClick={handleInstall} disabled={busy}>
              Update and restart
            </Button>
          )}
          <Button size="sm" variant="secondary" onClick={() => openExternal(info.url)}>
            View release
          </Button>
          <Button size="sm" variant="ghost" onClick={handleDismiss} disabled={busy}>
            Dismiss
          </Button>
        </div>
      </div>
      {info.kind === 'server' && (
        <div className="mt-1 flex items-center gap-2 flex-wrap" style={{ color: 'var(--color-text-secondary)' }}>
          <span>To upgrade:</span>
          {info.upgradeCommands.map((cmd, i) => (
            <span key={cmd} className="flex items-center gap-2">
              {i > 0 && <span>or</span>}
              <code
                style={{
                  fontFamily: 'var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace)',
                  background: 'var(--color-bg-primary)', borderRadius: 4, padding: '0 6px',
                }}
              >
                {cmd}
              </code>
            </span>
          ))}
        </div>
      )}
      {notesOpen && (
        <div
          data-testid="update-notes"
          className="mt-2 p-3 rounded-lg overflow-y-auto"
          style={{ maxHeight: 260, backgroundColor: 'var(--color-bg-primary)', border: '1px solid var(--color-border)' }}
        >
          {info.notes && info.notes.trim()
            ? <Markdown text={info.notes} />
            : <span style={{ color: 'var(--color-text-secondary)' }}>No release notes were published for this release.</span>}
        </div>
      )}
    </div>
  )
}
