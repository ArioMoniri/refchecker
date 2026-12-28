import { describe, expect, it } from 'vitest'
import { refNumber, refRequestId, withServerRefIds } from './referenceIdentity'
import { applyStyleToReference } from './styleIssues'

const ids = (results) => withServerRefIds(results).map((r) => r.server_ref_id)

describe('withServerRefIds', () => {
  it("keeps the server's own numbers, also after a removal left a gap", () => {
    expect(ids([{ index: 1 }, { index: 2 }, { index: 4 }, { index: 5 }])).toEqual(['1', '2', '4', '5'])
  })
  it('prefers the uid, then an id', () => {
    expect(ids([{ uid: 'r9', id: 'manual-7', index: 1 }])).toEqual(['r9'])
    expect(ids([{ index: 1 }, { id: 'manual-7', index: 2 }])).toEqual(['1', 'manual-7'])
  })
  it('names the position when a number is missing or shared', () => {
    expect(ids([{ index: 1 }, {}, { index: 3 }, { index: 3 }])).toEqual(['1', 'pos:1', 'pos:2', 'pos:3'])
  })
  it('drops empty issues that would stop the page', () => {
    expect(withServerRefIds([{ index: 1, errors: [null, { error_type: 'year' }] }])[0].errors).toEqual([{ error_type: 'year' }])
  })
  it('replaces an issue list that is not a list, and leaves a missing one missing', () => {
    const [ref] = withServerRefIds([{ index: 1, status: 'warning', errors: {}, warnings: 'oops' }])
    expect(ref).toMatchObject({ status: 'warning', errors: [], warnings: [] })
    expect(ref).not.toHaveProperty('suggestions')
  })
})

describe('refRequestId', () => {
  it('does not mistake the row number for the server number', () => {
    // Row 3 on screen (0-based) that the server knows as 5.
    expect(refRequestId({ index: 3, server_ref_id: '5' })).toBe('5')
    // Built from live messages: only the 0-based position is known.
    expect(refRequestId({ index: 3 })).toBe('4')
    expect(refNumber({ index: 3 })).toBe(4)
  })
})

describe('applyStyleToReference', () => {
  it('sets a difference the style allows aside instead of dropping it', () => {
    const warning = { error_type: 'venue', error_details: 'Venue mismatch', cited_value: 'J Example Stud', actual_value: 'Journal of Example Studies' }
    const ref = { venue: 'J Example Stud', errors: [], warnings: [warning] }
    const styled = applyStyleToReference(ref, 'vancouver')
    expect(styled.warnings).toEqual([])
    expect(styled.style_hidden).toEqual([warning])
    const plain = { errors: [], warnings: [] }
    expect(applyStyleToReference(plain, 'vancouver')).toBe(plain)
  })
})
