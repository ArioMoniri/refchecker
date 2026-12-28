import { readFileSync } from 'node:fs'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import * as formatters from '../utils/formatters'
import { EXPORT_NOW, exportEverything } from './fixtures/exportCheck'

/** Written by the exporters of commit 8bb10ff2, before the redesign. */
const before = JSON.parse(readFileSync('src/test/fixtures/exports.8bb10ff2.json', 'utf8'))

/**
 * Changed on purpose since then, and compared in full with the agreed text:
 * suggestions are written out (text, CSV notes), a likely hallucination carries
 * its reason (diff), the text report counts references as the page does, and a
 * cited/actual pair stays on one line (text, diff).
 */
const agreed = JSON.parse(readFileSync('src/test/fixtures/exports.agreed.json', 'utf8'))

beforeEach(() => { vi.stubEnv('TZ', 'UTC'); vi.useFakeTimers(); vi.setSystemTime(new Date(EXPORT_NOW)) })
afterEach(() => { vi.useRealTimers(); vi.unstubAllEnvs() })

// Added on purpose after that commit: the last three CSV columns and JSONL keys.
const ADDED = ['unverified_kind', 'unverified_reason', 'notes']
const withoutAdded = (name, text) => {
  if (name.endsWith('.csv')) return text.replaceAll(/,unverified_kind,unverified_reason,notes$|,,,$/gm, '')
  if (!name.endsWith('.jsonl')) return text
  return text.split('\n').map((line) => line && JSON.stringify(Object.fromEntries(
    Object.entries(JSON.parse(line)).filter(([key]) => !ADDED.includes(key))))).join('\n')
}

it.each(Object.keys(before).filter((name) => !agreed[name]))('the redesign left the %s export unchanged', (name) => {
  expect(withoutAdded(name, exportEverything(formatters)[name])).toBe(before[name])
})

it.each(Object.keys(agreed))('the %s export is the agreed one', (name) => {
  expect(exportEverything(formatters)[name]).toBe(agreed[name])
})

it('covers every format', () => {
  expect(Object.keys(exportEverything(formatters)).sort()).toEqual(Object.keys(before).sort())
})
