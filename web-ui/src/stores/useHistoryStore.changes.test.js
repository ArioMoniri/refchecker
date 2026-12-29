import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getHistory: vi.fn(), getCheckDetail: vi.fn(), deleteCheck: vi.fn(), deleteBatch: vi.fn(), updateBatchLabel: vi.fn(), updateCheckLabel: vi.fn(),
}))
vi.mock('../utils/api', () => api)

import { useHistoryStore } from './useHistoryStore'
import { useCheckStore } from './useCheckStore'

const check = (id, more = {}) => ({ id, paper_title: `Example paper ${id}`, status: 'completed', ...more })
const get = () => useHistoryStore.getState()

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset().mockResolvedValue({ data: {} }))
  useCheckStore.setState({ status: 'idle', currentCheckId: null })
  useHistoryStore.setState({
    history: [], selectedCheckId: null, selectedCheck: null, selectedBatchId: null, selectedBatch: null,
    detailCache: {}, historyLimit: 50, hasOlder: false, detailError: null, isLoadingDetail: false,
  })
})

describe('older checks', () => {
  it('can be reached, and a refresh keeps them and the new-check row', async () => {
    api.getHistory.mockImplementation((limit) => Promise.resolve({ data: Array.from({ length: Math.min(limit, 60) }, (_, i) => check(i + 1)) }))
    useHistoryStore.setState({ history: [check(-1)] })
    await get().fetchHistory()
    expect(get().history).toHaveLength(51)
    expect(get().hasOlder).toBe(true)
    await get().showOlder()
    expect(get().hasOlder).toBe(false)
    await get().fetchHistory()
    expect(get().history).toHaveLength(61)
    expect(get().history[0].id).toBe(-1)
  })
})

describe('batches', () => {
  it('deletes the whole batch, and leaves its summary', async () => {
    useHistoryStore.setState({
      history: [check(1, { batch_id: 'b' }), check(3)],
      selectedBatchId: 'b', selectedBatch: { batch_id: 'b', checks: [check(1), check(2)] },
    })
    await get().deleteBatch('b')
    expect(api.deleteBatch).toHaveBeenCalledWith('b')
    expect(get().history.map((h) => h.id)).toEqual([-1, 3])
    expect(get()).toMatchObject({ selectedBatchId: null, selectedBatch: null, selectedCheckId: -1 })
  })

  it('keeps everything when the server refuses to delete', async () => {
    api.deleteBatch.mockRejectedValue(new Error('no'))
    useHistoryStore.setState({ history: [check(1, { batch_id: 'b' })] })
    await expect(get().deleteBatch('b')).rejects.toThrow('no')
    expect(get().history).toHaveLength(1)
  })

  it('renames the open summary too', async () => {
    useHistoryStore.setState({ history: [check(1, { batch_id: 'b' })], selectedBatch: { batch_id: 'b', batch_label: 'Old' } })
    await get().updateBatchLabel('b', 'New')
    expect(get().selectedBatch.batch_label).toBe('New')
    expect(get().history[0].batch_label).toBe('New')
  })

  it('shows that a paper is loading, and why it could not be opened', async () => {
    let fail
    api.getCheckDetail.mockReturnValue(new Promise((_, reject) => { fail = reject }))
    useHistoryStore.setState({ selectedBatchId: 'b' })
    const opening = get().openBatchChild(5)
    expect(get().isLoadingDetail).toBe(true)
    fail({ isAxiosError: true, message: 'Network Error' })
    await opening
    expect(get().isLoadingDetail).toBe(false)
    expect(get().detailError).toMatchObject({ id: 5, message: expect.stringContaining('did not answer') })
  })
})

it('a renamed check does not go back to its old name when it is opened again', async () => {
  useHistoryStore.setState({ history: [check(1)], detailCache: { 1: { check: check(1), fetchedAt: Date.now() } } })
  await get().updateLabel(1, 'New')
  expect(get().detailCache[1]).toBeUndefined()
})

it('a deleted running check does not come back', async () => {
  useCheckStore.setState({ status: 'checking', currentCheckId: 1 })
  useHistoryStore.setState({ history: [check(1, { status: 'in_progress' })] })
  await get().deleteCheck(1)
  api.getHistory.mockResolvedValue({ data: [] })
  await get().fetchHistory()
  expect(get().history).toEqual([])
})
