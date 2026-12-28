import { describe, it, expect, beforeEach, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

// Mock the api module
vi.mock('../utils/api', () => ({
  getHistory: vi.fn(() => Promise.resolve({ data: [] })),
  getCheckDetail: vi.fn(() => Promise.resolve({ data: {} })),
  deleteCheck: vi.fn(() => Promise.resolve({ data: {} })),
  updateCheckLabel: vi.fn(() => Promise.resolve({ data: {} })),
}))

describe('useHistoryStore', () => {
  beforeEach(() => {
    vi.resetModules()
  })

  it('should initialize with empty history', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())
    
    expect(result.current.history).toEqual([])
    expect(result.current.selectedCheckId).toBeNull()
    expect(result.current.selectedCheck).toBeNull()
    expect(result.current.isLoading).toBe(false)
  })

  it('should have fetchHistory method', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())
    
    expect(typeof result.current.fetchHistory).toBe('function')
  })

  it('should have selectCheck method', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())
    
    expect(typeof result.current.selectCheck).toBe('function')
  })

  it('should have deleteCheck method', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())
    
    expect(typeof result.current.deleteCheck).toBe('function')
  })

  it('should have updateLabel method', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())
    
    expect(typeof result.current.updateLabel).toBe('function')
  })

  it('should have clearSelection method', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())
    
    expect(typeof result.current.clearSelection).toBe('function')
  })

  it('should populate history results from live reference updates', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())

    act(() => {
      useHistoryStore.setState({
        history: [{ id: 42, status: 'in_progress', total_refs: 3, results: undefined }],
      })
    })

    act(() => {
      result.current.updateHistoryReference(42, 1, {
        title: 'Updated ref',
        status: 'hallucination',
        errors: [{ error_type: 'unverified' }],
      })
    })

    const updated = result.current.history.find(item => item.id === 42)
    expect(updated.results).toHaveLength(3)
    expect(updated.results[0].status).toBe('pending')
    expect(updated.results[1]).toMatchObject({
      index: 1,
      title: 'Updated ref',
      status: 'hallucination',
    })
  })

  it('should preserve live results when progress payload fields are undefined', async () => {
    const { useHistoryStore } = await import('./useHistoryStore')
    const { result } = renderHook(() => useHistoryStore())

    act(() => {
      useHistoryStore.setState({
        history: [{
          id: 43,
          status: 'in_progress',
          total_refs: 1,
          results: [{ index: 0, title: 'Live ref', status: 'verified' }],
        }],
      })
    })

    act(() => {
      result.current.updateHistoryProgress(43, {
        status: 'completed',
        results: undefined,
      })
    })

    const updated = result.current.history.find(item => item.id === 43)
    expect(updated.status).toBe('completed')
    expect(updated.results).toEqual([{ index: 0, title: 'Live ref', status: 'verified' }])
  })

  const load = async () => ({
    api: await import('../utils/api'),
    history: (await import('./useHistoryStore')).useHistoryStore,
    check: (await import('./useCheckStore')).useCheckStore,
  })

  it('refreshes the open check without showing the loading state in between', async () => {
    const { api, history } = await load()
    const seen = []
    history.setState({ selectedCheckId: 7, selectedCheck: { id: 7, status: 'completed', results: [{ title: 'old' }] }, history: [{ id: 7, status: 'completed' }] })
    const stop = history.subscribe((s) => seen.push([s.isLoadingDetail, s.selectedCheck?.results?.length]))
    api.getCheckDetail.mockResolvedValueOnce({ data: { id: 7, status: 'completed', results: [{ title: 'new' }] } })
    await history.getState().selectCheck(7, { force: true })
    stop()
    expect(seen.every(([loading, rows]) => !loading && rows === 1)).toBe(true)
    expect(history.getState().selectedCheck.results[0].title).toBe('new')
  })

  it('does not pull the reader back to a check they have left', async () => {
    const { api, history } = await load()
    let answer
    api.getCheckDetail.mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
    history.setState({ history: [{ id: 7, status: 'completed' }] })
    const loading = history.getState().selectCheck(7)
    await history.getState().selectCheck(-1)
    answer({ data: { id: 7, status: 'completed', results: [] } })
    await loading
    expect(history.getState()).toMatchObject({ selectedCheckId: -1, selectedCheck: null })
  })

  it('keeps the listed references of a run cancelled before it saved any', async () => {
    const { api, history, check } = await load()
    check.setState({
      status: 'checking', currentCheckId: 7, sessionId: 's', stats: {},
      references: [{ index: 0, title: 'Example study', status: 'pending' }, { index: 1, title: 'Another', status: 'verified' }],
    })
    api.getHistory.mockResolvedValueOnce({ data: [{ id: 7, status: 'cancelled' }] })
    api.getCheckDetail.mockResolvedValue({ data: { id: 7, status: 'cancelled', total_refs: 0, results: [] } })
    await history.getState().fetchHistory()
    expect(check.getState().references.map((r) => r.status)).toEqual(['pending', 'verified'])
    expect(check.getState().stats).toMatchObject({ total_refs: 2, processed_refs: 1, progress_percent: 50 })
  })
})
