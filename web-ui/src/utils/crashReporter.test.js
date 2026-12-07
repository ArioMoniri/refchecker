import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({ tauri: false }))

vi.mock('./tauriBridge', () => ({
  isTauri: () => mocks.tauri,
}))

import {
  _resetCrashReporterForTests,
  buildCrashIssueUrl,
  buildCrashPayload,
  CRASH_ENDPOINT,
  reportCrash,
} from './crashReporter'

function okResponse(body) {
  return { ok: true, json: async () => body }
}

describe('crashReporter', () => {
  beforeEach(() => {
    _resetCrashReporterForTests()
    mocks.tauri = false
    globalThis.fetch = vi.fn(async (url, init) => okResponse({
      saved: true, id: 'abc', report: { id: 'abc', ...JSON.parse(init.body) },
    }))
  })

  afterEach(() => {
    delete globalThis.fetch
  })

  it('posts a redacted payload with the component stack', async () => {
    const err = new TypeError('failed with sk-abcdefghijklmnop')
    const res = await reportCrash({ kind: 'react', error: err, componentStack: '\n    at Foo\n    at App' })
    expect(res.saved).toBe(true)
    expect(res.id).toBe('abc')
    expect(globalThis.fetch).toHaveBeenCalledTimes(1)
    const [url, init] = globalThis.fetch.mock.calls[0]
    expect(url).toBe(CRASH_ENDPOINT)
    expect(init.method).toBe('POST')
    const body = JSON.parse(init.body)
    expect(body.source).toBe('web-ui')
    expect(body.kind).toBe('react')
    expect(body.type).toBe('TypeError')
    expect(body.message).not.toContain('abcdefghijklmnop')
    expect(body.component_stack).toContain('at Foo')
    expect(Array.isArray(body.log_tail)).toBe(true)
  })

  it('uses the desktop source inside Tauri', () => {
    mocks.tauri = true
    expect(buildCrashPayload({ error: new Error('x') }).source).toBe('desktop')
  })

  it('sends only the page path, never the query string', () => {
    window.history.pushState({}, '', '/history/3?token=secret#x')
    const payload = buildCrashPayload({ error: new Error('x') })
    expect(payload.page).toBe('/history/3')
    window.history.pushState({}, '', '/')
  })

  it('deduplicates identical errors and shares the first result', async () => {
    const err = new Error('same thing')
    const first = await reportCrash({ kind: 'window.onerror', error: err })
    const second = await reportCrash({ kind: 'react', error: err })
    expect(globalThis.fetch).toHaveBeenCalledTimes(1)
    expect(first.saved).toBe(true)
    expect(second.saved).toBe(true)
    expect(second.skipped).toBe('deduplicated')
  })

  it('rate-limits distinct errors', async () => {
    for (let i = 0; i < 8; i += 1) {
      await reportCrash({ error: new Error(`distinct ${i}`) })
    }
    expect(globalThis.fetch).toHaveBeenCalledTimes(5)
  })

  it('ignores benign browser noise', async () => {
    const res = await reportCrash({ error: new Error('ResizeObserver loop limit exceeded') })
    expect(res.saved).toBe(false)
    expect(globalThis.fetch).not.toHaveBeenCalled()
  })

  it('never throws when the backend is down or returns an error', async () => {
    globalThis.fetch = vi.fn(async () => { throw new Error('offline') })
    await expect(reportCrash({ error: new Error('a') })).resolves.toMatchObject({ saved: false })
    globalThis.fetch = vi.fn(async () => ({ ok: false, status: 429, json: async () => ({}) }))
    await expect(reportCrash({ error: new Error('b') })).resolves.toMatchObject({ saved: false })
  })

  it('handles non-Error rejection reasons', async () => {
    const res = await reportCrash({ kind: 'unhandledrejection', error: { weird: true } })
    expect(res.saved).toBe(true)
    const body = JSON.parse(globalThis.fetch.mock.calls[0][1].body)
    expect(body.message).toContain('weird')
    await expect(reportCrash({ error: undefined })).resolves.toBeDefined()
  })

  it('builds a prefilled GitHub issue URL without the report body', () => {
    const url = buildCrashIssueUrl('someone/fork', {
      exception_type: 'TypeError', message: 'x is undefined\nmore', source: 'web-ui',
      refchecker_version: '3.3.0', count: 2, traceback: 'SECRET TRACEBACK',
    })
    const parsed = new URL(url)
    expect(parsed.origin + parsed.pathname).toBe('https://github.com/someone/fork/issues/new')
    expect(parsed.searchParams.get('title')).toBe('Crash report: TypeError: x is undefined')
    const body = parsed.searchParams.get('body')
    expect(body).toContain('paste')
    expect(body).toContain('Review it first')
    expect(body).not.toContain('SECRET TRACEBACK')
  })

  it('falls back to the upstream repo for an invalid repo value', () => {
    expect(buildCrashIssueUrl('not a repo', {})).toContain('https://github.com/markrussinovich/refchecker/issues/new')
  })
})
