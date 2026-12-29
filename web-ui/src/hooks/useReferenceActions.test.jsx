import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  addReferenceToCheck: vi.fn(), removeReferenceFromCheck: vi.fn(), suggestAlternativeReference: vi.fn(), verifyReferenceInCheck: vi.fn(), getCheckDetail: vi.fn(),
}))
vi.mock('../utils/api', async () => ({ ...await vi.importActual('../utils/api'), ...api }))

import useReferenceActions from './useReferenceActions'
import { useCheckStore } from '../stores/useCheckStore'
import { useHistoryStore } from '../stores/useHistoryStore'
import { useRecheckStore } from '../stores/useRecheckStore'
import { withServerRefIds } from '../utils/referenceIdentity'

const check = (id) => ({ id, status: 'completed', results: withServerRefIds([1, 2].map((index) => ({ index, title: `Check ${id} study ${index}`, status: 'verified' }))) })
const open = (id) => act(() => useHistoryStore.setState({ selectedCheckId: id, selectedCheck: check(id) }))
const row = check(1).results[1]

// Start an action in check 1, open check 2, then let the server answer.
let resolve, reject
const pending = () => new Promise((res, rej) => { resolve = res; reject = rej })

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset().mockImplementation(pending))
  useCheckStore.setState({ currentCheckId: null, references: [], status: 'idle' })
  useRecheckStore.setState({ running: {}, notStored: {} })
  useHistoryStore.setState({ selectedCheckId: 1, selectedCheck: check(1), history: [], detailCache: {} })
})

describe('an answer that arrives after the reader opened another check', () => {
  it('shows no alternatives there, and marks no row of that check as busy', async () => {
    const { result } = renderHook(() => useReferenceActions())
    act(() => { result.current.handleSuggestAlt(row, 1) })
    expect(result.current.isSuggesting('2')).toBe(true)
    open(2)
    expect(result.current.isSuggesting('2')).toBe(false)
    await act(async () => { resolve({ data: { candidates: [{ title: 'For check 1' }] } }) })
    expect(result.current.suggestFor).toBeNull()
  })

  it('offers no Undo there, which would add the reference to the wrong check', async () => {
    const { result } = renderHook(() => useReferenceActions())
    act(() => { result.current.handleRemoveRef(row, 1) })
    open(2)
    await act(async () => { resolve({ data: {} }) })
    expect(result.current.removedRefs).toEqual([])
    expect(useHistoryStore.getState().selectedCheck).toEqual(check(2))
  })

  it.each(['handleRemoveRef', 'handleSuggestAlt', 'handleReverify'])('%s: a failure is not reported on a row of that check', async (action) => {
    const { result } = renderHook(() => useReferenceActions())
    act(() => { result.current[action](row, 1) })
    open(2)
    await act(async () => { reject(new Error('no network')) })
    expect(result.current.notice).toBeNull()
    expect(useHistoryStore.getState().selectedCheck).toEqual(check(2))
  })
})

it('still shows each result in the check it belongs to', async () => {
  const { result } = renderHook(() => useReferenceActions())
  act(() => { result.current.handleSuggestAlt(row, 1) })
  await act(async () => { resolve({ data: { candidates: [] } }) })
  expect(result.current.suggestFor).toEqual({ ref_id: '2', candidates: [] })
  act(() => { result.current.handleRemoveRef(row, 1) })
  await act(async () => { resolve({ data: {} }) })
  expect(result.current.removedRefs).toHaveLength(1)
})

it('says so when a result was not stored because the reference was removed, also after a visit to another check', async () => {
  const { result } = renderHook(() => useReferenceActions())
  act(() => { result.current.handleReverify(row, 1) })
  open(2)
  const detail = 'The result was not stored: the reference was removed while it was being checked.'
  await act(async () => { reject({ response: { status: 409, data: { detail } } }) })
  expect(result.current.notice).toBeNull()
  open(1)
  expect(result.current.notice).toEqual({ tone: 'error', text: `Check 1 study 2: ${detail}` })
  act(() => result.current.clearNotice())
  expect(result.current.notice).toBeNull()
})

it('Undo puts the same reference back, with its uid and its names as they were', async () => {
  const { result } = renderHook(() => useReferenceActions())
  act(() => { result.current.handleRemoveRef({ ...row, uid: 'r2', authors: ['Roe, J.', 'Doe, A.'] }, 1) })
  await act(async () => { resolve({ data: {} }) })
  act(() => { result.current.handleRestoreRef(result.current.removedRefs[0]) })
  expect(api.addReferenceToCheck).toHaveBeenCalledWith(1, expect.objectContaining({ uid: 'r2', authors: ['Roe, J.', 'Doe, A.'] }))
})

it('sends one re-check of a reference at a time', async () => {
  const { result } = renderHook(() => useReferenceActions())
  act(() => { result.current.handleReverify(row, 1); result.current.handleReverify(row, 1) })
  expect(api.verifyReferenceInCheck).toHaveBeenCalledTimes(1)
  expect(result.current.isReverifying('2')).toBe(true)
  await act(async () => { reject(new Error('no network')) })
  expect(result.current.isReverifying('2')).toBe(false)
})

it('Undo brings back what the paper says about the reference', async () => {
  const { result } = renderHook(() => useReferenceActions())
  const citation_contexts = [{ sentence: 'As shown [2].' }]
  act(() => { result.current.handleRemoveRef({ ...row, uid: 'r2', cited_url: 'https://example.org/a', citation_contexts }, 1) })
  await act(async () => { resolve({ data: {} }) })
  act(() => { result.current.handleRestoreRef(result.current.removedRefs[0]) })
  expect(api.addReferenceToCheck).toHaveBeenCalledWith(1, expect.objectContaining({ cited_url: 'https://example.org/a', from_paper: { citation_contexts } }))
})
