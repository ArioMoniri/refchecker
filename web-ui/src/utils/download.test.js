import { afterEach, describe, expect, it, vi } from 'vitest'
import { downloadBlob, filenameFromDisposition } from './download'

describe('downloadBlob', () => {
  afterEach(() => vi.restoreAllMocks())

  it('clicks a temporary anchor with the file name', () => {
    URL.createObjectURL = vi.fn(() => 'blob:mock')
    URL.revokeObjectURL = vi.fn()
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    downloadBlob(new Blob(['x']), 'run.references.csv')
    expect(click).toHaveBeenCalledTimes(1)
    const anchor = click.mock.contexts[0]
    expect(anchor.download).toBe('run.references.csv')
    expect(anchor.href).toBe('blob:mock')
    expect(document.querySelector('a[download]')).toBeNull()
  })
})

describe('filenameFromDisposition', () => {
  it('reads plain and RFC 5987 names, with a fallback', () => {
    expect(filenameFromDisposition('attachment; filename="Pilot.summary.json"', 'x')).toBe('Pilot.summary.json')
    expect(filenameFromDisposition("attachment; filename*=UTF-8''Pilot%20run.csv", 'x')).toBe('Pilot run.csv')
    expect(filenameFromDisposition(undefined, 'summary.json')).toBe('summary.json')
  })
})
