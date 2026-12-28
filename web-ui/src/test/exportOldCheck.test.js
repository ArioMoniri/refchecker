import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import * as formatters from '../utils/formatters'
import { exportEverything } from './fixtures/exportCheck'

/** A check as version 3.4.20 stored it (written with that version's code). */
const stored = JSON.parse(readFileSync('../tests/fixtures/check_3_4_20.json', 'utf8')).check_history
const references = JSON.parse(stored.results_json)
const files = exportEverything(formatters, {
  paperTitle: stored.paper_title, paperSource: stored.paper_source, references,
  stats: { total_refs: stored.total_refs, errors_count: stored.errors_count, warnings_count: stored.warnings_count },
})

describe('exports of a check stored by 3.4.20', () => {
  it.each(Object.keys(files))('%s is complete', (name) => {
    const text = files[name]
    expect(text).not.toMatch(/undefined|\[object Object\]|NaN/)
    const wanted = name.startsWith('corrections-only') || name.startsWith('diff')
      ? references.filter(formatters.hasReferenceCorrection) : references
    expect(wanted.length).toBeGreaterThan(1)
    for (const reference of wanted) expect(text).toContain(reference.title)
  })
  it('writes the corrected values', () => {
    expect(files['corrected.bibtex']).toContain('2018')
    expect(files['corrected.bibtex']).toContain('J Other Stud')
    expect(files['original.bibtex']).not.toContain('2018')
  })
})
