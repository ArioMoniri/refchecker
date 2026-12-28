import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as formatters from '../utils/formatters'
import { EXPORT_NOW, exportEverything } from './fixtures/exportCheck'

/** Written by the exporters of commit 8bb10ff2, before the redesign. */
const before = JSON.parse(readFileSync('src/test/fixtures/exports.8bb10ff2.json', 'utf8'))

beforeEach(() => { vi.stubEnv('TZ', 'UTC'); vi.useFakeTimers(); vi.setSystemTime(new Date(EXPORT_NOW)) })
afterEach(() => { vi.useRealTimers(); vi.unstubAllEnvs() })

it.each(Object.keys(before))('the redesign left the %s export unchanged', (name) => {
  expect(exportEverything(formatters)[name]).toBe(before[name])
})

it('covers every format', () => {
  expect(Object.keys(exportEverything(formatters)).sort()).toEqual(Object.keys(before).sort())
})
