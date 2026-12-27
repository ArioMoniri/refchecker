import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import StatusMark from './StatusMark'
import { VERDICTS, getVerdict, verdictKey } from '../../utils/verdicts'
import { isHollowMark, nodePath } from '../../utils/graphMarks'

describe('verdict marks', () => {
  it('draws a different shape and a different word for every verdict', () => {
    const shapes = Object.keys(VERDICTS).map((key) => {
      const { container, unmount } = render(<StatusMark status={key} />)
      // Colour removed: what is left must still tell them apart.
      const shape = container.querySelector('svg').innerHTML.replace(/var\([^)]*\)/g, '')
      unmount()
      return shape
    })
    expect(new Set(shapes).size).toBe(Object.keys(VERDICTS).length)
    const labels = Object.values(VERDICTS).map((v) => v.label)
    expect(new Set(labels).size).toBe(labels.length)
  })

  it('names itself, unless a word next to it already does', () => {
    const { rerender } = render(<StatusMark status="hallucination" />)
    expect(screen.getByRole('img', { name: 'Likely hallucinated' })).toBeTruthy()
    rerender(<StatusMark status="hallucination" decorative />)
    expect(screen.queryByRole('img')).toBeNull()
  })

  it('never shows an unrecognised status as a pass', () => {
    for (const status of ['brand-new-state', '', null, undefined, 'constructor']) {
      expect(verdictKey(status)).toBe('unknown')
      expect(getVerdict(status).label).toBe('Unknown')
    }
    expect(verdictKey('hallucinated')).toBe('hallucination')
  })

  it('keeps graph nodes apart without colour', () => {
    const looks = ['verified', 'error', 'warning', 'hallucination', 'unverified']
      .map((key) => `${nodePath(key, 0, 0, 4)}|${isHollowMark(key)}`)
    expect(new Set(looks).size).toBe(5)
  })
})
