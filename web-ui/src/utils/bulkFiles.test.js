import { describe, expect, it } from 'vitest'
import { addBulkFiles, MAX_BATCH } from './bulkFiles'

const files = (...names) => names.map((name) => ({ name }))

describe('addBulkFiles', () => {
  it('names what it leaves out', () => {
    const { files: kept, messages } = addBulkFiles(files('a.pdf'), files('b.bib', 'photo.png'))
    expect(kept.map((f) => f.name)).toEqual(['a.pdf', 'b.bib'])
    expect(messages).toEqual(['1 file left out, the format is not supported: photo.png.'])
  })

  it('keeps an archive by itself, and says why it was not mixed in', () => {
    expect(addBulkFiles([], files('all.zip'))).toEqual({ files: files('all.zip'), messages: [] })
    const mixed = addBulkFiles(files('a.pdf'), files('all.zip'))
    expect(mixed.files).toEqual(files('a.pdf'))
    expect(mixed.messages[0]).toMatch(/checked by itself/)
  })

  it('says how many are over the limit', () => {
    const many = Array.from({ length: MAX_BATCH + 2 }, (_, i) => ({ name: `${i}.pdf` }))
    const { files: kept, messages } = addBulkFiles([], many)
    expect(kept).toHaveLength(MAX_BATCH)
    expect(messages[0]).toContain('the other 2')
  })
})
