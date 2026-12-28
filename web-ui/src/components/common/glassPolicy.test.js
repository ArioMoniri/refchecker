import { describe, expect, it } from 'vitest'
import { MAX_REFRACT_AREA, glassMode, refracts } from './glassPolicy'

describe('glassMode', () => {
  it('frosts by default', () => {
    expect(glassMode()).toBe('frost')
  })

  it.each([
    [{ supportsBackdrop: false }],
    [{ reducedTransparency: true }],
    [{ moreContrast: true }],
    [{ desktopLinux: true }],
    [{ userChoice: true }],
  ])('is solid for %o', (input) => {
    expect(glassMode(input)).toBe('solid')
  })
})

describe('refracts', () => {
  it('bends a moving control, and menus up to the area limit', () => {
    expect(MAX_REFRACT_AREA).toBe(40000)
    expect(refracts({ mode: 'frost', kind: 'control', moving: true })).toBe(true)
    expect(refracts({ mode: 'frost', kind: 'control' })).toBe(false)
    expect(refracts({ mode: 'frost', kind: 'menu', width: 200, height: 200 })).toBe(true)
    expect(refracts({ mode: 'frost', kind: 'menu', width: 40001, height: 1 })).toBe(false)
    expect(refracts({ mode: 'frost', kind: 'menu' })).toBe(false)
  })

  it('never bends bars, dialogs, unknown kinds, or anything in solid mode', () => {
    expect(refracts({ mode: 'frost', kind: 'bar', width: 10, height: 10 })).toBe(false)
    expect(refracts({ mode: 'frost', kind: 'dialog', width: 10, height: 10 })).toBe(false)
    expect(refracts({ mode: 'frost', kind: 'card', width: 10, height: 10 })).toBe(false)
    expect(refracts({ mode: 'solid', kind: 'control', moving: true })).toBe(false)
    expect(refracts({ mode: 'solid', kind: 'menu', width: 10, height: 10 })).toBe(false)
  })
})
