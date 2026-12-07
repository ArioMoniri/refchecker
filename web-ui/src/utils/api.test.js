import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => {
  const apiInstance = {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
    interceptors: {
      request: { use: vi.fn() },
      response: { use: vi.fn() },
    },
  }

  return {
    apiInstance,
    create: vi.fn(() => apiInstance),
  }
})

vi.mock('axios', () => ({
  default: {
    create: mocks.create,
  },
}))

import * as api from './api'

describe('batch api helpers', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('posts JSON to the batch URL endpoint', () => {
    const payload = { urls: ['2401.12345'], use_llm: false }

    api.startBatchCheck(payload)

    expect(mocks.apiInstance.post).toHaveBeenCalledWith('/check/batch', payload, {
      timeout: 0,
    })
  })

  it('posts multipart form data to the batch files endpoint', () => {
    const formData = new FormData()
    formData.append('batch_label', 'Batch files')

    api.startBatchFileCheck(formData)

    expect(mocks.apiInstance.post).toHaveBeenCalledWith('/check/batch/files', formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 0,
    })
  })

  it('posts to the batch cancellation endpoint', () => {
    api.cancelBatch('batch-123')

    expect(mocks.apiInstance.post).toHaveBeenCalledWith('/cancel/batch/batch-123')
  })

  it('patches the batch label endpoint', () => {
    api.updateBatchLabel('batch-123', 'Renamed batch')

    expect(mocks.apiInstance.patch).toHaveBeenCalledWith('/batch/batch-123', {
      batch_label: 'Renamed batch',
    })
  })
})

describe('single-check export', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  const filteredRefs = [{ errors: [{ error_type: 'year', error_details: 'Year mismatch' }], warnings: [] }]

  it('uses the GET route when there is no per-reference keep-list', () => {
    api.exportCheckFile(7, { fmt: 'md' })

    expect(mocks.apiInstance.post).not.toHaveBeenCalled()
    expect(mocks.apiInstance.get).toHaveBeenCalledTimes(1)
    expect(mocks.apiInstance.get.mock.calls[0][0]).toMatch(/^\/export\/7\/file\?fmt=md/)
  })

  it('POSTs the keep-list with the report options in the body', async () => {
    mocks.apiInstance.post.mockResolvedValue({ data: 'blob' })

    const res = await api.exportCheckFile(7, {
      fmt: 'pdf', corrections: true, include: ['summary', 'issues'],
      summary: { totalRefs: 1 }, filteredRefs,
    })

    expect(res).toEqual({ data: 'blob' })
    expect(mocks.apiInstance.get).not.toHaveBeenCalled()
    expect(mocks.apiInstance.post).toHaveBeenCalledWith('/export/7/file', {
      fmt: 'pdf',
      corrections: true,
      include: 'summary,issues',
      summary: { totalRefs: 1 },
      filtered_refs: filteredRefs,
    }, { responseType: 'blob', timeout: 60000 })
  })

  it.each([404, 405])('falls back to GET when the POST route is missing (%i)', async (status) => {
    mocks.apiInstance.post.mockRejectedValue({ response: { status } })
    mocks.apiInstance.get.mockResolvedValue({ data: 'legacy' })

    const res = await api.exportCheckFile(7, { fmt: 'html', filteredRefs })

    expect(res).toEqual({ data: 'legacy' })
    expect(mocks.apiInstance.get.mock.calls[0][0]).toMatch(/^\/export\/7\/file\?fmt=html/)
    expect(mocks.apiInstance.get.mock.calls[0][0]).not.toContain('filtered')
  })

  it('does not mask a real export failure behind the GET fallback', async () => {
    const failure = { response: { status: 500 } }
    mocks.apiInstance.post.mockRejectedValue(failure)

    await expect(api.exportCheckFile(7, { filteredRefs })).rejects.toBe(failure)
    expect(mocks.apiInstance.get).not.toHaveBeenCalled()
  })

  it('publish forwards the keep-list as filtered_refs', () => {
    api.publishCheck(7, { adapter: 'quick_link', filteredRefs })

    expect(mocks.apiInstance.post.mock.calls[0][0]).toBe('/export/7/publish')
    expect(mocks.apiInstance.post.mock.calls[0][1].filtered_refs).toEqual(filteredRefs)
  })
})
