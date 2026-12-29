import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getLLMUsage: vi.fn(), getCheckDetail: vi.fn(), removeReferenceFromCheck: vi.fn(), verifyReferenceInCheck: vi.fn(),
}))
vi.mock('../../utils/api', async () => {
  const actual = await vi.importActual('../../utils/api')
  const quiet = Object.fromEntries(Object.entries(actual).map(([k, v]) => [k, typeof v === 'function' ? vi.fn(() => Promise.resolve({ data: {} })) : v]))
  return { ...quiet, ...api }
})
// The paper card fetches thumbnails and authors; it is not what is tested here.
vi.mock('./StatusSection', () => ({ default: () => null }))

import MainPanel from './MainPanel'
import { useCheckStore } from '../../stores/useCheckStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useStyleStore } from '../../stores/useStyleStore'
import { withServerRefIds } from '../../utils/referenceIdentity'

const refs = (...statuses) => statuses.map((status, i) => ({
  index: i + 1, title: `Example study ${i + 1}`, authors: ['Jane Roe'], year: 2020, status, errors: [], warnings: [],
}))

function show(check) {
  useHistoryStore.setState({
    selectedCheckId: 7, isLoadingDetail: false, history: [], detailCache: {}, selectedBatchId: null,
    selectedCheck: { id: 7, ...check, results: withServerRefIds(check.results) },
  })
  return render(<MainPanel />)
}
const summary = () => within(screen.getByRole('region', { name: 'Summary' }))

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset())
  api.getLLMUsage.mockResolvedValue({ data: { input_tokens: 12000, output_tokens: 900, cost_usd: 0.034, calls: 3, by_flow: {}, by_model: {} } })
  useCheckStore.setState({ currentCheckId: null, references: [], statusFilter: [], status: 'idle' })
  useStyleStore.setState({ format: 'plaintext' })
})

describe('results of a run that is not whole', () => {
  it.each([
    ['in_progress', refs('verified', 'verified', 'checking', 'pending')],
    ['cancelled', refs('verified', 'verified', 'pending', 'pending')],
  ])('%s: shows what the language model used, and no score', async (status, results) => {
    show({ status, total_refs: 4, processed_refs: 2, results })
    expect(await summary().findByText(/13K tok/)).toBeInTheDocument()
    expect(summary().queryByText('Citation health')).toBeNull()
  })

  it('error: nothing looks as if it were still running, and the totals say they are partial', async () => {
    const { container } = show({ status: 'error', total_refs: 4, processed_refs: 2, results: refs('verified', 'verified', 'checking', 'pending') })
    expect([...container.querySelectorAll('.rc-ref-verdict')].map((el) => el.textContent))
      .toEqual(['Verified', 'Verified', 'Not checked', 'Not checked'])
    expect(summary().getByText(/This check failed before it finished\. 2 references have no result/)).toBeInTheDocument()
    expect(summary().getByRole('button', { name: /export/i })).toBeDisabled()
  })

  it('cancelled before anything was saved: says so and claims nothing about the document', () => {
    show({ status: 'cancelled', total_refs: 0, processed_refs: 0, results: [] })
    expect(summary().getByText(/stopped early, before any result was saved/)).toBeInTheDocument()
    expect(screen.queryByText(/No references found/)).toBeNull()
    // The same words on the References and the Corrections tab.
    expect(screen.getAllByText(/No result was saved before it stopped/)).toHaveLength(2)
    expect(screen.queryByText(/This check has no references/)).toBeNull()
  })

  it('failed before anything was saved: neither tab claims the document has no references', () => {
    show({ status: 'error', total_refs: 0, processed_refs: 0, results: [] })
    expect(screen.getAllByText(/It ended before any reference was saved/)).toHaveLength(2)
    expect(screen.queryByText(/This check has no references/)).toBeNull()
  })

  it('cancelled, from a server that does not send processed_refs: not taken as fully checked', () => {
    show({ status: 'cancelled', total_refs: 4, results: refs('verified', 'pending', 'pending', 'pending') })
    expect(summary().getByText('1/4 checked')).toBeInTheDocument()
    expect(summary().queryByText('Citation health')).toBeNull()
  })
})

it('offers the form instead of an empty page when nothing is selected', () => {
  useCheckStore.setState({ status: 'error' })
  useHistoryStore.setState({ selectedCheckId: null, selectedCheck: null, selectedBatchId: null })
  render(<MainPanel />)
  expect(screen.getByRole('heading', { name: 'Check paper references' })).toBeInTheDocument()
})

it('removes the reference in the row, keeps the list on screen while it reloads, and shows what the server has', async () => {
  // A stand-in for the server: numbers from 1, and gaps stay after a removal.
  let stored = refs('verified', 'verified', 'verified', 'verified', 'verified')
  api.removeReferenceFromCheck.mockImplementation(async (_check, id) => { stored = stored.filter((r) => String(r.index) !== id); return { data: {} } })
  let answer
  api.getCheckDetail.mockImplementation(() => new Promise((resolve) => {
    answer = () => resolve({ data: { id: 7, status: 'completed', total_refs: stored.length, processed_refs: stored.length, results: withServerRefIds(stored) } })
  }))
  const { container } = show({ status: 'completed', total_refs: 5, processed_refs: 5, results: stored })
  const titles = () => [...container.querySelectorAll('.rc-ref-title')].map((el) => el.textContent.slice(-1)).join('')

  for (const [rowIndex, left] of [[3, '1235'], [3, '123']]) {
    fireEvent.click(within(container.querySelectorAll('[data-reference-row]')[rowIndex]).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(answer).toBeTypeOf('function'))
    // Not replaced by "Loading references...", which would send the page to the top.
    expect(titles()).toBe(left)
    await act(async () => { answer() })
    answer = undefined
    expect(titles()).toBe(left)
    expect(stored.map((r) => r.title.slice(-1)).join('')).toBe(left)
  }
})

it('a running check stays on screen when its stored copy cannot be read', () => {
  useCheckStore.setState({ currentCheckId: 7, status: 'checking', references: [] })
  useHistoryStore.setState({ selectedCheckId: 7, isLoadingDetail: false, history: [], detailCache: {}, selectedBatchId: null, selectedCheck: null, detailError: { id: 7, message: 'The server answered with an error (502).' } })
  render(<MainPanel />)
  expect(screen.queryByText('This check could not be opened')).toBeNull()
  expect(screen.getByRole('region', { name: 'Summary' })).toBeInTheDocument()
  act(() => { useCheckStore.setState({ status: 'idle', currentCheckId: null }) })
  expect(screen.getByText('This check could not be opened')).toBeInTheDocument()
  useHistoryStore.setState({ detailError: null })
})

it('an AI-only run shows no reference counts or citation check, and says what ran on both tabs', () => {
  show({ status: 'completed', total_refs: 0, processed_refs: 0, results: [], extraction_method: 'ai_only' })
  expect(screen.queryByRole('region', { name: 'Summary' })).toBeNull()
  expect(screen.queryByRole('button', { name: 'Open citation check' })).toBeNull()
  expect(screen.getAllByText('References were not checked')).toHaveLength(2)
})
