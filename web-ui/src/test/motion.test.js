import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { DURATION, cameraMs, flash, jumpTo, scrollBehavior } from '../utils/motion'

/** The motion rules of docs/DESIGN_SYSTEM.md, checked on the source. */
const css = readFileSync('src/index.css', 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
const code = readdirSync('src', { recursive: true })
  .map((name) => join('src', String(name)))
  .filter((name) => /\.jsx?$/.test(name) && !/\.test\.|src\/test\//.test(name))
  .map((name) => [name, readFileSync(name, 'utf8')])
const withMatch = (pattern) => code.filter(([, text]) => pattern.test(text)).map(([name]) => name)
const token = (name) => css.match(new RegExp(`${name}:\\s*([^;]+);`))[1]

describe('motion in the stylesheet', () => {
  it('has the same durations as utils/motion.js', () => {
    expect([token('--dur-1'), token('--dur-2'), token('--dur-3'), token('--dur-signal')])
      .toEqual([DURATION.press, DURATION.move, DURATION.panel, DURATION.signal].map((ms) => `${ms}ms`))
  })

  it('moves only opacity, transform and colour', () => {
    const allowed = /^(opacity|transform|visibility|color|background-color|border-color|outline-color|none)$/
    const transitions = [...css.matchAll(/transition:\s*([^;]+);/g)].map((m) => m[1])
      .filter((value) => value !== 'var(--control-transition)')
    transitions.push(token('--control-transition'))
    expect(transitions.flatMap((value) => value.split(',')).map((part) => part.trim().split(' ')[0])
      .filter((property) => !allowed.test(property))).toEqual([])

    const frames = [...css.matchAll(/@keyframes\s+[\w-]+\s*\{((?:[^{}]*\{[^{}]*\})*)\s*\}/g)].map((m) => m[1])
    expect(frames.length).toBe([...css.matchAll(/@keyframes/g)].length)
    const animated = frames.flatMap((body) => [...body.matchAll(/([\w-]+)\s*:/g)].map((m) => m[1]))
    expect(animated.filter((property) => !allowed.test(property))).toEqual([])
  })

  it('takes durations and the curve from the tokens', () => {
    const timed = [...css.matchAll(/(?:transition|animation):\s*([^;]+);/g)].map((m) => m[1])
    expect(timed.filter((value) => /cubic-bezier|\bease\b(?!\))|ease-/.test(value.replace(/var\(--ease\)/g, '')))).toEqual([])
  })

  it('loops only for work in progress', () => {
    const loops = [...css.matchAll(/([^{}]+)\{[^{}]*animation:[^;]*infinite[^{}]*\}/g)].map((m) => m[1].trim())
    expect([...new Set(loops.flatMap((s) => s.split(',').map((x) => x.trim())))].sort())
      .toEqual(['.animate-spin', '.rc-progress-busy > span'])
  })
})

describe('motion in the components', () => {
  it('has no decorative loops and no transitions of its own', () => {
    expect(withMatch(/animate-(pulse|bounce|ping)|transition-all|linkDirectionalParticles|animejs/)).toEqual([])
    expect(withMatch(/transition: ['"`][^'"`]*\d+m?s/)).toEqual([])
  })

  it('scrolls through scrollBehavior(), which follows the system setting', () => {
    expect(withMatch(/['"]smooth['"]/)).toEqual(['src/utils/motion.js'])
  })
})

describe('utils/motion', () => {
  const { matchMedia } = window
  afterEach(() => { window.matchMedia = matchMedia; vi.useRealTimers() })

  it('cuts instead of moving under reduced motion', () => {
    expect([scrollBehavior(), cameraMs(500)]).toEqual(['smooth', 500])
    window.matchMedia = (query) => ({ matches: /reduced-motion/.test(query) })
    expect([scrollBehavior(), cameraMs(500)]).toEqual(['auto', 0])
  })

  it('keeps the ring for the full time when a second jump lands on the same place', () => {
    vi.useFakeTimers()
    const el = document.createElement('div')
    flash(el)
    vi.advanceTimersByTime(1000)
    flash(el)
    vi.advanceTimersByTime(1000)
    expect(el.classList.contains('rc-flash')).toBe(true)
    vi.advanceTimersByTime(600)
    expect(el.classList.contains('rc-flash')).toBe(false)
  })

  describe('jumpTo', () => {
    const target = (moves) => {
      const el = document.body.appendChild(document.createElement('div'))
      let top = 900
      el.getBoundingClientRect = () => ({ top })
      el.scrollIntoView = vi.fn(() => { if (moves) top -= 100 })
      return el
    }
    const ringed = (el) => el.classList.contains('rc-flash')
    afterEach(() => { document.body.replaceChildren() })

    it('corrects the position and rings the target when the scroll has ended', () => {
      vi.useFakeTimers()
      const el = target(true)
      jumpTo(el)
      vi.advanceTimersByTime(700)
      expect(el.scrollIntoView).toHaveBeenCalledTimes(1)
      expect(ringed(el)).toBe(false)
      document.dispatchEvent(new Event('scrollend'))
      expect(el.scrollIntoView).toHaveBeenCalledTimes(2)
      expect(ringed(el)).toBe(true)
      vi.advanceTimersByTime(3000)
      expect(el.scrollIntoView).toHaveBeenCalledTimes(2)
      expect(ringed(el)).toBe(false)
    })

    it('does not pull the page back once the user scrolls', () => {
      vi.useFakeTimers()
      const el = target(true)
      jumpTo(el)
      vi.advanceTimersByTime(200)
      window.dispatchEvent(new Event('wheel'))
      vi.advanceTimersByTime(3000)
      expect(el.scrollIntoView).toHaveBeenCalledTimes(1)
    })

    it('rings a target that is already in place without waiting', () => {
      vi.useFakeTimers()
      const el = target(false)
      jumpTo(el)
      vi.advanceTimersByTime(100)
      expect(ringed(el)).toBe(true)
    })
  })
})
