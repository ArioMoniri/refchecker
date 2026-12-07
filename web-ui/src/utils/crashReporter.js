/**
 * Frontend crash reporter.
 *
 * Sends React render crashes (from the app-wide ErrorBoundary), uncaught
 * errors (window "error") and unhandled promise rejections to the local
 * backend (`POST /api/crash-reports`), which redacts them and saves them with
 * the shared Python crash reporter (refchecker.utils.crash_report). Reports
 * stay on the machine that runs the backend; nothing is uploaded anywhere.
 *
 * Rules: never throws, deduplicates identical errors, rate-limits itself, and
 * never reports its own failures.
 */

import { isTauri } from './tauriBridge'
import { getRecentConsoleLines, redactText } from './diagnostics'

export const CRASH_ENDPOINT = '/api/crash-reports'
const DEDUPE_WINDOW_MS = 60 * 1000
const RATE_LIMIT = 5
const RATE_WINDOW_MS = 60 * 1000
const MAX_STACK = 16000
const MAX_MESSAGE = 2000
const IGNORED_MESSAGES = [
  /ResizeObserver loop/i, // benign browser notice, not a crash
  /^Script error\.?$/i,   // cross-origin script with no details
]

const recentSignatures = new Map()
let sentTimes = []
let installed = false
let sending = 0

/** Reset internal state (tests only). */
export function _resetCrashReporterForTests() {
  recentSignatures.clear()
  sentTimes = []
  sending = 0
}

function toError(value) {
  if (value instanceof Error) return value
  if (value && typeof value === 'object' && ('message' in value || 'stack' in value)) {
    return { name: value.name || 'Error', message: String(value.message || ''), stack: String(value.stack || '') }
  }
  let text
  try { text = typeof value === 'string' ? value : JSON.stringify(value) } catch { text = String(value) }
  return { name: 'Error', message: String(text || 'Unknown error'), stack: '' }
}

function signatureOf(type, message, stack) {
  const firstFrame = String(stack || '').split('\n').find((l) => /\bat\b|@/.test(l)) || ''
  // Strip origins so the desktop app's random sidecar port doesn't defeat dedupe.
  return `${type}|${message}|${firstFrame.replace(/[a-z]+:\/\/[^/\s)]*/gi, '')}`
}

/**
 * Build the payload sent to the backend. Exported so the ErrorBoundary can
 * offer "Copy report" even when the backend could not be reached.
 */
export function buildCrashPayload({ kind = 'error', error, componentStack } = {}) {
  const err = toError(error)
  const page = typeof window !== 'undefined' && window.location ? window.location.pathname : ''
  return {
    source: isTauri() ? 'desktop' : 'web-ui',
    kind,
    type: String(err.name || 'Error').slice(0, 200),
    message: redactText(String(err.message || '')).slice(0, MAX_MESSAGE),
    stack: redactText(String(err.stack || '')).slice(0, MAX_STACK),
    component_stack: componentStack ? redactText(String(componentStack)).slice(0, 8000) : undefined,
    page,
    browser: typeof navigator !== 'undefined' ? String(navigator.userAgent || '').slice(0, 300) : '',
    log_tail: getRecentConsoleLines(200),
    timestamp: new Date().toISOString(),
  }
}

/**
 * Decide whether to send. Returns `{ send: true, sig }`, or `{ send: false,
 * previous }` where `previous` is the in-flight/finished promise of an
 * identical report sent within the dedupe window (so a React crash that also
 * surfaced via window.onerror still learns its report was saved).
 */
function gate(payload) {
  if (!payload.message && !payload.stack) return { send: false }
  if (IGNORED_MESSAGES.some((re) => re.test(payload.message))) return { send: false }
  const now = Date.now()
  const sig = signatureOf(payload.type, payload.message, payload.stack)
  const last = recentSignatures.get(sig)
  if (last && now - last.t < DEDUPE_WINDOW_MS) return { send: false, previous: last.promise }
  sentTimes = sentTimes.filter((t) => now - t < RATE_WINDOW_MS)
  if (sentTimes.length >= RATE_LIMIT) return { send: false }
  if (recentSignatures.size > 100) {
    for (const [k, v] of recentSignatures) if (now - v.t >= DEDUPE_WINDOW_MS) recentSignatures.delete(k)
  }
  sentTimes.push(now)
  return { send: true, sig, now }
}

async function post(payload) {
  sending += 1
  try {
    const res = await fetch(CRASH_ENDPOINT, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    })
    if (!res || !res.ok) return { saved: false, id: null, report: null }
    const body = await res.json()
    return { saved: !!body?.saved, id: body?.id || null, report: body?.report || null }
  } catch {
    return { saved: false, id: null, report: null }
  } finally {
    sending -= 1
  }
}

/**
 * Report a crash. Resolves to `{ saved, id, report, payload }` (`saved:false`
 * when skipped or the backend is unreachable). Never rejects.
 */
export async function reportCrash({ kind = 'error', error, componentStack } = {}) {
  let payload = null
  try {
    payload = buildCrashPayload({ kind, error, componentStack })
    if (sending > 0 && kind !== 'react') {
      // An error raised while a report is in flight is most likely our own.
      return { saved: false, id: null, report: null, payload, skipped: 'busy' }
    }
    const decision = gate(payload)
    if (!decision.send) {
      if (decision.previous) {
        const prev = await decision.previous
        return { ...prev, payload, skipped: 'deduplicated' }
      }
      return { saved: false, id: null, report: null, payload, skipped: 'limited' }
    }
    if (typeof fetch !== 'function') return { saved: false, id: null, report: null, payload }
    const promise = post(payload)
    recentSignatures.set(decision.sig, { t: decision.now, promise })
    const result = await promise
    return { ...result, payload }
  } catch {
    return { saved: false, id: null, report: null, payload }
  }
}

/** Global listeners for uncaught errors and unhandled rejections. Idempotent. */
export function installCrashReporter() {
  if (installed || typeof window === 'undefined') return
  installed = true
  try {
    window.addEventListener('error', (e) => {
      try {
        // Resource load failures (img/script 404) bubble here without .error.
        if (!e || (!e.error && !e.message)) return
        reportCrash({ kind: 'window.onerror', error: e.error || { name: 'Error', message: e.message, stack: `${e.filename || ''}:${e.lineno || ''}:${e.colno || ''}` } })
      } catch { /* never throw from a global handler */ }
    })
    window.addEventListener('unhandledrejection', (e) => {
      try {
        reportCrash({ kind: 'unhandledrejection', error: e?.reason })
      } catch { /* never throw from a global handler */ }
    })
  } catch { /* swallow */ }
}

/** Pretty JSON for "Copy report" / downloads. */
export function crashReportToText(report) {
  try { return JSON.stringify(report, null, 2) } catch { return String(report) }
}

/**
 * Prefilled "new issue" URL for a crash report. Only a short summary goes in
 * the URL; the user pastes the copied report themselves after reviewing it.
 */
export function buildCrashIssueUrl(repo, report) {
  const safeRepo = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(repo || '') ? repo : 'markrussinovich/refchecker'
  const type = report?.exception_type || report?.type || 'Error'
  const firstLine = String(report?.message || '').split('\n')[0].slice(0, 80)
  const title = `Crash report: ${type}${firstLine ? `: ${firstLine}` : ''}`
  const body = [
    '## What happened',
    '',
    '<!-- What were you doing when RefChecker crashed? -->',
    '',
    '## Crash summary',
    '',
    `- Source: ${report?.source || 'unknown'}`,
    `- Version: ${report?.refchecker_version || 'unknown'}`,
    `- OS: ${report?.os || 'unknown'}`,
    `- Error: ${type}`,
    `- Seen: ${report?.count || 1} time(s), last at ${report?.last_seen || report?.timestamp || 'unknown'}`,
    '',
    '## Crash report',
    '',
    '<!-- The full report was copied to your clipboard. Review it first (it is',
    '     redacted, but check for anything you do not want public), then paste',
    '     it below inside the ```json block. -->',
    '',
    '```json',
    '',
    '```',
    '',
  ].join('\n')
  return `https://github.com/${safeRepo}/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`
}
