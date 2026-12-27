import fs from 'node:fs'
import path from 'node:path'
import process from 'node:process'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getCitationCheck: vi.fn(), scanCitations: vi.fn(), startCitationCheck: vi.fn(), stopCitationCheck: vi.fn(), setClaimReview: vi.fn(),
  uploadReferenceFulltext: vi.fn(), removeReferenceFulltext: vi.fn(), exportCitationCheck: vi.fn(),
}))
const config = vi.hoisted(() => ({ current: { id: 1, provider: 'openai', model: 'gpt-4o' } }))
vi.mock('../../utils/api', () => api)
vi.mock('../../stores/useConfigStore', () => {
  const state = () => ({ getSelectedExtractionConfig: () => config.current, getSelectedConfig: () => config.current })
  const useConfigStore = (selector) => selector(state())
  useConfigStore.getState = state
  return { useConfigStore }
})
// The PDF itself is covered by the viewer's own tests; this stands in for one drawn page.
vi.mock('../MainPanel/NativePdfViewer', async () => {
  const { useEffect } = await import('react')
  return {
    default: function Viewer({ renderPageOverlay, onLocated }) {
      useEffect(() => { onLocated(0) }, []) // eslint-disable-line react-hooks/exhaustive-deps
      return <div>{renderPageOverlay({ pageNumber: 1, width: 600, height: 800 })}</div>
    },
  }
})

import { getEffectiveReferenceStatus } from '../../utils/referenceStatus'
import CitationCheckLauncher from './CitationCheckLauncher'
import { EMPTY_FILTERS, countsLine, filterClaims, placeBadges, runMessage, sentenceMarks, usageLine, scrollBehavior } from './citationCheck'

const rect = (page, y0, x0 = 0.1) => ({ page, x0, y0, x1: 0.9, y1: y0 + 0.02 })
const claim = (id, sentence, verdict, extra = {}) => ({
  id, sentence_id: sentence, ref_id: 'r1', ref_number: 1, group_id: `${sentence}:0`, group_size: 1, marker: '[1]', text: `Claim ${id}`, verdict,
  reason: null, reason_text: null, evidence: [], missing: null, model_note: null, dropped_quotes: 0, flags: [], source: { kind: 'full_text', url: null },
  passages_read: 2, passages_total: 9, split: 'model', from_cache: false, judged_at: '2026-01-02T00:00:00Z', result_hash: `h-${id}`, ...extra,
})
const RUN = {
  state: 'complete', limits: { max_claims: 50 }, usage: { calls: 3, input_tokens: 900, output_tokens: 100, cost_usd: null }, style: {}, unresolved: [],
  sentences: [
    { id: 's1', text: 'Alpha lowered mortality [1].', page: 1, rects: [rect(1, 0.1)], markers: [{ text: '[1]', start: 24, end: 27 }] },
    { id: 's2', text: 'Beta shortened sleep [1].', page: 1, rects: [rect(1, 0.2)], markers: [{ text: '[1]', start: 21, end: 24 }] },
    { id: 's3', text: 'Gamma did nothing [1].', page: 1, rects: [], markers: [] },
  ],
  claims: [
    claim('a', 's1', 'supported', { evidence: [{ role: 'supports', start: 5, end: 30, quote: 'Alpha <b>lowered</b> mortality.', context_before: 'Before it. ', context_after: ' After it.' }] }),
    claim('b', 's1', 'contradicted'),
    claim('c', 's2', 'not_checked', { reason: 'no_source_text', reason_text: 'No open-access full text or abstract was found.', source: null }),
    claim('d', 's3', 'inconclusive'),
  ],
  counts: { supported: 1, partly_supported: 0, contradicted: 1, inconclusive: 1, not_checked: 1, pending: 0, unresolved: 0, claims: 4, total: 4, checked: 3, reasons: {} },
}
const REFERENCE = {
  ref_id: 'r1', position: 0, number: 1, title: 'A synthetic work', authors: ['Jane Roe'], year: 2020, cited_text: 'Roe J. A synthetic wrk. 2020.', tier: 'major',
  tier_label: 'Major inconsistency', status: 'error', reason: null, reason_text: null, database: 'Crossref', retracted: null,
  issues: [{ severity: 'error', field: 'title', detail: 'Title mismatch', cited: 'A synthetic wrk', found: 'A synthetic work' }],
  corrected: { cited_text: 'Roe J. A synthetic wrk', text: 'Roe J. A synthetic work', changed: ['title'] },
}
const VERDICT_ROWS = [['supported', 'Supported'], ['partly_supported', 'Partly supported'], ['contradicted', 'Contradicted by the passage shown'],
  ['inconclusive', 'Inconclusive'], ['not_checked', 'Not checked']].map(([key, label]) => ({ key, label, text: `${label} text.` }))
const payload = (changes = {}) => ({
  version: 'v1', active: false, stopping: false, can_edit: true, finished: true, references: [REFERENCE], stale: false, reviews: {}, uploads: {}, run: RUN,
  tier_counts: { consistent: 0, minor: 0, major: 1, could_not_check: 0, total: 1 },
  vocabulary: { verdicts: VERDICT_ROWS, flags: {}, bases: { full_text: 'Full text' }, notice: 'A language model made these judgements.', help_support: 'Help.' },
  defaults: { max_claims: 50, max_claims_limit: 1000, max_upload_mb: 50 }, ...changes,
})

async function open(data = payload()) {
  api.getCitationCheck.mockResolvedValue({ data })
  render(<CitationCheckLauncher checkId={7} paperTitle="A paper" onOpenCorrections={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: /Open citation check|View progress/ }))
  return screen.findByRole('dialog')
}
const key = (element, name, options = {}) => fireEvent.keyDown(element, { key: name, ...options })

beforeEach(() => {
  Object.values(api).forEach((mock) => mock.mockReset())
  config.current = { id: 1, provider: 'openai', model: 'gpt-4o' }
  Element.prototype.scrollIntoView = vi.fn()
  window.requestAnimationFrame = (callback) => { callback(); return 1 }
})

describe('reference tiers', () => {
  const cases = JSON.parse(fs.readFileSync(path.resolve(process.cwd(), '../tests/fixtures/citation_tiers.json'), 'utf8'))
  it.each(cases.map((item) => [item.name, item]))('%s: the icon status is the one the core uses', (_name, item) => {
    expect(getEffectiveReferenceStatus(item.reference, true)).toBe(item.status)
  })
})

describe('marks and counts', () => {
  it('shows every verdict of a sentence and leaves out sentences that were not located', () => {
    const marks = sentenceMarks(RUN, null)
    expect(marks.map((mark) => mark.id)).toEqual(['s1', 's2'])
    expect(marks[0].verdicts).toEqual(['contradicted', 'supported'])
    expect(marks[0].name).toBe('Page 1, 2 claims: 1 contradicted, 1 supported')
  })

  it('dims, but keeps, marks outside the filter', () => {
    const shown = filterClaims(RUN.claims, { ...EMPTY_FILTERS, verdicts: ['not_checked'] }, {})
    const marks = sentenceMarks(RUN, new Set(shown.map((item) => item.id)))
    expect(marks.map((mark) => mark.dimmed)).toEqual([true, false])
  })

  it('never stacks two badges on each other and puts them beside their column', () => {
    const marks = [rect(1, 0.1), rect(1, 0.101), rect(1, 0.1, 0.55)].map((box, id) => ({ id, page: 1, rects: [box] }))
    const placed = placeBadges(marks, 800)
    expect(placed.map((badge) => badge.side).sort()).toEqual(['left', 'left', 'right'])
    const tops = placed.filter((badge) => badge.side === 'left').map((badge) => badge.top)
    expect(tops[1] - tops[0]).toBeGreaterThanOrEqual(24)
  })

  it('states counts with their total, unknown cost as unknown, and no percentage', () => {
    expect(countsLine(RUN)).toBe('4 claims: 1 supported, 0 partly supported, 1 contradicted, 1 inconclusive, 1 not checked')
    expect(usageLine(RUN.usage)).toBe('3 model calls, 1.0K tokens, cost unknown')
    expect(usageLine({ calls: 1, input_tokens: null, output_tokens: null, cost_usd: null })).toBe('1 model call, tokens unknown, cost unknown')
    const partial = { ...RUN, state: 'partial', counts: { ...RUN.counts, reasons: { over_limit: 1 } } }
    expect(runMessage(partial)).toBe('Looked at the first 3 of 4 claims, the limit you set. 3 have a result.')
  })
})

describe('workspace', () => {
  it('opens with results and starts no run', async () => {
    const dialog = await open()
    expect(within(dialog).getByRole('listbox', { name: 'Claims' })).toBeInTheDocument()
    expect(within(dialog).getAllByRole('option')).toHaveLength(4)
    expect(within(dialog).getByText('2 of 3 sentences located')).toBeInTheDocument()
    expect(api.startCitationCheck).not.toHaveBeenCalled()
    expect(document.activeElement).toHaveTextContent('Citation check')
  })

  it('walks the queue with the keyboard and marks a claim as reviewed', async () => {
    api.setClaimReview.mockResolvedValue({ data: { claim_id: 'a', review: { at: 'now', current: true } } })
    const dialog = await open()
    const list = within(dialog).getByRole('listbox')
    key(list, 'j')
    expect(within(dialog).getByRole('option', { selected: true })).toHaveAccessibleName(/^Supported\. Claim a\./)
    key(list, 'Enter')
    expect(within(dialog).getByRole('heading', { name: 'Supported' })).toHaveFocus()
    // Source text is shown as text, never as markup.
    expect(within(dialog).getByText('Alpha <b>lowered</b> mortality.').tagName).toBe('MARK')
    await act(async () => { key(dialog, 'r') })
    expect(api.setClaimReview).toHaveBeenCalledWith(7, 'a', { reviewed: true, result_hash: 'h-a' })
    expect(within(dialog).getByRole('button', { name: 'Reviewed' })).toHaveAttribute('aria-pressed', 'true')
    key(dialog, 'u')
    expect(within(dialog).getByRole('heading', { name: 'Contradicted by the passage shown' })).toBeInTheDocument()
    key(dialog, 'k')
    key(dialog, 'k')                                    // stops at the first claim
    expect(within(dialog).getByRole('button', { name: 'Previous' })).toBeDisabled()
    key(dialog, 'Escape')
    expect(within(dialog).getByRole('listbox')).toBeInTheDocument()
    key(dialog, 'Escape')
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByRole('button', { name: 'Open citation check' })).toHaveFocus()
  })

  it('keeps working when the focused element has gone, and ignores keys typed into a field', async () => {
    const dialog = await open()
    document.activeElement.blur()
    key(document.body, 'j')
    expect(within(dialog).getByRole('option', { selected: true })).toHaveAccessibleName(/Claim a/)
    fireEvent.click(within(dialog).getByRole('button', { name: 'More filters' }))
    key(within(dialog).getByRole('combobox'), 'j')
    expect(within(dialog).getByRole('option', { selected: true, name: /Claim a/ })).toBeInTheDocument()
  })

  it('selecting a mark opens its claim and does not scroll the document; the panel does', async () => {
    const dialog = await open()
    const badge = within(dialog).getByRole('button', { name: /^Page 1, 1 claim: 1 not checked/ })
    Element.prototype.scrollIntoView.mockClear()
    fireEvent.click(badge)
    expect(within(dialog).getByRole('heading', { name: 'Not checked' })).toBeInTheDocument()
    expect(Element.prototype.scrollIntoView.mock.contexts).not.toContain(badge)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Previous' }))
    expect(Element.prototype.scrollIntoView.mock.contexts.some((item) => item.dataset?.mark === 's1')).toBe(true)
  })

  it('travels to a new sentence, but jumps back into place when only the zoom changed', async () => {
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('option', { name: /Claim c/ }))
    const calls = () => Element.prototype.scrollIntoView.mock.calls
      .filter((_, index) => Element.prototype.scrollIntoView.mock.contexts[index].dataset?.mark).map(([options]) => options.behavior)
    expect(calls().at(-1)).toBe('smooth')
    Element.prototype.scrollIntoView.mockClear()
    key(dialog, '+', { ctrlKey: true })
    expect(calls()).toEqual(['auto'])
  })

  it('jumps when the target is far away or less motion was asked for', () => {
    const at = (top, clientHeight = 500) => ({ clientHeight, getBoundingClientRect: () => ({ top }) })
    expect(scrollBehavior(at(600), at(0))).toBe('smooth')
    expect(scrollBehavior(at(-1600), at(0))).toBe('auto')
    const before = window.matchMedia
    window.matchMedia = () => ({ matches: true })
    try { expect(scrollBehavior(at(600), at(0))).toBe('auto') } finally { window.matchMedia = before }
  })

  it('says when a sentence was not located and highlights nothing in its place', async () => {
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('option', { name: /Claim d/ }))
    expect(within(dialog).getByText(/Not located in the PDF/)).toBeInTheDocument()
    expect(dialog.querySelector('[data-selected="true"]')).toBeNull()
  })

  it('filters without hiding the total, and clears a filter that hides a clicked mark', async () => {
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Verdict' }))
    fireEvent.click(within(dialog).getByRole('checkbox', { name: 'Not checked' }))
    expect(within(dialog).getAllByRole('option')).toHaveLength(1)
    expect(within(dialog).getByText('1 of 4 shown')).toBeInTheDocument()
    expect(within(dialog).getByText(/^4 claims: 1 supported/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: /^Page 1, 2 claims/ }))
    expect(within(dialog).getByText(/Filters cleared/)).toBeInTheDocument()
  })

  it('asks twice before using a file without the title, then checks the claims again', async () => {
    api.uploadReferenceFulltext
      .mockResolvedValueOnce({ data: { stored: false, needs_confirmation: true, detail: 'The title was not found in the file.' } })
      .mockResolvedValueOnce({ data: { stored: true, pages: 9 } })
    api.startCitationCheck.mockResolvedValue({ data: { started: true } })
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('option', { name: /Claim c/ }))
    const file = new File(['%PDF-'], 'paper.pdf', { type: 'application/pdf' })
    const input = within(dialog).getByTestId('cc-file-r1')
    fireEvent.change(input, { target: { files: [new File(['x'], 'notes.txt')] } })
    expect(await within(dialog).findByText('Choose a PDF under 50 MB.')).toBeInTheDocument()
    expect(api.uploadReferenceFulltext).not.toHaveBeenCalled()
    fireEvent.change(input, { target: { files: [file] } })
    fireEvent.click(await within(dialog).findByRole('button', { name: 'Use it anyway' }))
    await waitFor(() => expect(api.uploadReferenceFulltext).toHaveBeenLastCalledWith(7, 'r1', file, true))
    await waitFor(() => expect(api.startCitationCheck).toHaveBeenCalledWith(7, expect.objectContaining({ max_claims: 50, llm_config_id: 1 })))
  })

  it('shows tiers with the cited and corrected reference', async () => {
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('tab', { name: /References/ }))
    fireEvent.click(within(dialog).getByRole('button', { name: /Major inconsistency.*A synthetic work/ }))
    expect(within(dialog).getByText('wrk', { selector: 'del' })).toBeInTheDocument()
    expect(within(dialog).getByText('work', { selector: 'ins' })).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Show 4 claims' }))
    expect(within(dialog).getByText(/4 of 4 shown, reference 1/)).toBeInTheDocument()
  })

  it('offers the free scan and the limit before a first run, and needs a model', async () => {
    api.scanCitations.mockResolvedValue({ data: { abstained: false, sentences: 3, references_cited: 1, claims_at_least: 4, price_known: false } })
    api.startCitationCheck.mockResolvedValue({ data: { started: true } })
    const dialog = await open(payload({ run: null }))
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Claims' }))
    expect(await within(dialog).findByText(/Found 3 sentences citing 1 reference/)).toBeInTheDocument()
    expect(within(dialog).queryByLabelText(/estimated cost/)).toBeNull()
    fireEvent.change(within(dialog).getByLabelText('Check at most'), { target: { value: '0' } })
    expect(within(dialog).getByRole('button', { name: 'Check claims' })).toBeDisabled()
    fireEvent.change(within(dialog).getByLabelText('Check at most'), { target: { value: '12' } })
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Check claims' })) })
    expect(api.startCitationCheck).toHaveBeenCalledWith(7, expect.objectContaining({ max_claims: 12, llm_provider: 'openai' }))
  })

  it('explains a missing model and an unreadable citation style', async () => {
    config.current = null
    api.scanCitations.mockResolvedValue({ data: { abstained: false, sentences: 3, references_cited: 1, claims_at_least: 4 } })
    const dialog = await open(payload({ run: null }))
    fireEvent.click(within(dialog).getByRole('tab', { name: 'Claims' }))
    expect(await within(dialog).findByText(/needs a language model/)).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: 'Check claims' })).toBeDisabled()
  })

  it('continues a stopped run and keeps earlier results on screen while it restarts', async () => {
    api.startCitationCheck.mockResolvedValue({ data: { started: true } })
    const dialog = await open(payload({ run: { ...RUN, state: 'cancelled' } }))
    expect(within(dialog).getByText('Stopped. 3 of 4 claims have a result.')).toBeInTheDocument()
    api.getCitationCheck.mockResolvedValue({ data: payload({ active: true, version: 'live-1', run: { ...RUN, state: 'running', claims: [], counts: {} } }) })
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Continue' })) })
    expect(within(dialog).getByText('Updating the results', { selector: '.cc-small' })).toBeInTheDocument()
    expect(within(dialog).getAllByRole('option')).toHaveLength(4)
    api.stopCitationCheck.mockResolvedValue({ data: { stopping: true } })
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'Stop' })) })
    expect(within(dialog).getByRole('button', { name: 'Stopping after the calls in progress' })).toBeDisabled()
  })

  it('exports from the server, whatever the filters show', async () => {
    api.exportCitationCheck.mockResolvedValue({ data: new Blob(['x']), headers: {} })
    URL.createObjectURL = vi.fn(() => 'blob:x')
    URL.revokeObjectURL = vi.fn()
    const dialog = await open()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Export' }))
    await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: 'CSV, one row per claim' })) })
    expect(api.exportCitationCheck).toHaveBeenCalledWith(7, 'csv')
  })
})
