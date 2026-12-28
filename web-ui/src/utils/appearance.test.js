import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const root = document.documentElement

function mockMedia(matching) {
  window.matchMedia = vi.fn((query) => ({ matches: matching.some((part) => query.includes(part)), addEventListener() {}, removeEventListener() {} }))
}

describe('appearance', () => {
  let api
  const matchMedia = window.matchMedia
  beforeEach(async () => {
    vi.clearAllMocks()
    vi.resetModules()
    vi.stubGlobal('CSS', { supports: () => true, escape: (s) => s })
    mockMedia([])
    api = await import('./appearance')
  })
  afterEach(() => { window.matchMedia = matchMedia; vi.unstubAllGlobals() })

  it.each([
    ['light', ['dark'], 'light'],
    ['dark', [], 'dark'],
    ['system', ['dark'], 'dark'],
    ['system', [], 'light'],
  ])('writes class and data-theme together: %s with system %o', (theme, media, expected) => {
    mockMedia(media)
    expect(api.applyTheme(theme)).toBe(expected)
    expect(root.classList.contains('dark')).toBe(expected === 'dark')
    expect(root.getAttribute('data-theme')).toBe(expected)
  })

  it('turns glass solid when the user asks for less transparency, and back', () => {
    expect(api.setReduceTransparency(true)).toBe('solid')
    expect(root.getAttribute('data-glass')).toBe('solid')
    expect(api.getReduceTransparency()).toBe(true)
    expect(localStorage.setItem).toHaveBeenCalledWith(api.REDUCE_TRANSPARENCY_KEY, '1')
    expect(api.setReduceTransparency(false)).toBe('frost')
    expect(root.hasAttribute('data-glass')).toBe(false)
  })

  it.each(['prefers-reduced-transparency', 'prefers-contrast'])('follows %s', (query) => {
    mockMedia([query])
    expect(api.applyGlassMode()).toBe('solid')
  })

  it('is solid where the browser cannot blur', async () => {
    vi.stubGlobal('CSS', { supports: () => false })
    expect(api.currentGlassMode()).toBe('solid')
  })

  it('leaves bending off for the page as a whole', () => {
    api.applyGlassMode()
    expect(root.getAttribute('data-glisse-refraction')).toBe('off')
  })
})
