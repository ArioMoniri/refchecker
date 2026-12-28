import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { VERDICTS } from '../utils/verdicts'

/** Reads the real stylesheet, so the numbers cannot drift from what ships. */
const css = readFileSync('src/index.css', 'utf8')
const block = (selector) => {
  const start = css.indexOf(`${selector} {`)
  return Object.fromEntries(
    [...css.slice(start, css.indexOf('\n}', start)).matchAll(/^\s*(--[\w-]+):\s*([^;]+);/gm)].map((m) => [m[1], m[2].trim()]),
  )
}
const light = block(':root')
const THEMES = { light, dark: { ...light, ...block('.dark') } }

function parse(value) {
  const hex = /^#([0-9a-f]{6})$/i.exec(value)
  if (hex) return [0, 2, 4].map((i) => parseInt(hex[1].slice(i, i + 2), 16)).concat(1)
  const nums = value.match(/[\d.]+/g).map(Number)
  return [nums[0], nums[1], nums[2], nums[3] ?? 1]
}
const over = ([r, g, b, a], base) => [r, g, b].map((c, i) => c * a + base[i] * (1 - a)).concat(1)
const luminance = (rgb) => {
  const [r, g, b] = rgb.slice(0, 3).map((c) => {
    const v = c / 255
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
export const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

const TEXT = ['--color-text-primary', '--color-text-secondary', '--color-text-muted', '--color-accent-text', '--color-link',
  '--color-error', '--color-warning', '--color-success', '--color-suggestion', '--color-hallucination']
const SURFACES = ['--color-bg-primary', '--color-surface', '--color-bg-tertiary', '--color-bg-hover', '--sidebar-bg']

describe.each(Object.entries(THEMES))('%s theme contrast', (_name, t) => {
  const colour = (name) => parse(t[name])

  it('keeps every text colour at 4.5:1 or more on every surface it is used on', () => {
    const low = []
    for (const text of TEXT) {
      for (const surface of SURFACES) {
        const ratio = contrast(colour(text), colour(surface))
        if (ratio < 4.5) low.push(`${text} on ${surface}: ${ratio.toFixed(2)}`)
      }
    }
    expect(low).toEqual([])
  })

  it('keeps each verdict word at 4.5:1 on its own tint', () => {
    const low = []
    for (const [key, verdict] of Object.entries(VERDICTS)) {
      const name = (v) => /var\((--[\w-]+)\)/.exec(v)?.[1]
      const base = colour('--color-surface')
      const tint = name(verdict.bg) ? over(colour(name(verdict.bg)), base) : base
      const ratio = contrast(colour(name(verdict.color)), tint)
      if (ratio < 4.5) low.push(`${key}: ${ratio.toFixed(2)}`)
    }
    expect(low).toEqual([])
  })

  // Muted text is not allowed on these fills; docs/DESIGN_SYSTEM.md says so.
  it('keeps the label of a status button at 4.5:1, at rest and under the pointer', () => {
    const low = []
    for (const kind of ['success', 'warning', 'error']) {
      for (const state of ['', '-hover']) {
        const fill = over(colour(`--status-${kind}-fill${state}`), colour('--color-surface'))
        for (const text of [`--color-${kind}`, '--color-text-primary', '--color-text-secondary']) {
          const ratio = contrast(colour(text), fill)
          if (ratio < 4.5) low.push(`${text} on ${kind}${state}: ${ratio.toFixed(2)}`)
        }
      }
    }
    expect(low).toEqual([])
  })

  it('keeps the sign inside a status mark at 3:1 on its fill', () => {
    for (const verdict of ['--color-error', '--color-warning', '--color-success', '--color-suggestion', '--color-hallucination', '--color-text-muted']) {
      expect(contrast(colour('--color-on-status'), colour(verdict)), verdict).toBeGreaterThanOrEqual(3)
    }
  })

  it('keeps button labels at 4.5:1 and control outlines at 3:1', () => {
    expect(contrast(colour('--color-on-accent'), colour('--color-accent'))).toBeGreaterThanOrEqual(4.5)
    expect(contrast(colour('--color-on-accent'), colour('--color-accent-hover'))).toBeGreaterThanOrEqual(4.5)
    expect(contrast([255, 255, 255, 1], colour('--color-destructive'))).toBeGreaterThanOrEqual(4.5)
    expect(contrast(colour('--color-border-control'), colour('--color-surface'))).toBeGreaterThanOrEqual(3)
    expect(contrast(colour('--color-text-primary'), colour('--color-mark-bg'))).toBeGreaterThanOrEqual(4.5)
  })

  it('keeps text on glass readable whatever is behind it', () => {
    const backdrops = { white: [255, 255, 255, 1], black: [0, 0, 0, 1], red: colour('--color-error'), amber: [255, 191, 0, 1] }
    const low = []
    for (const [where, backdrop] of Object.entries(backdrops)) {
      const glass = over(colour('--glass-tint'), backdrop)
      for (const text of ['--color-text-primary', '--color-text-secondary']) {
        const ratio = contrast(colour(text), glass)
        if (ratio < 4.5) low.push(`${text} over ${where}: ${ratio.toFixed(2)}`)
      }
    }
    expect(low).toEqual([])
  })
})
