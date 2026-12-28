import { readFileSync, readdirSync } from 'node:fs'
import { dirname, join, normalize } from 'node:path'
import { describe, expect, it } from 'vitest'

/** Rules of docs/DESIGN_SYSTEM.md that a review would miss, checked on the source. */
const files = readdirSync('src', { recursive: true })
  .map((name) => join('src', String(name)))
  .filter((name) => /\.(jsx?|css)$/.test(name) && !/\.test\.|src\/test\//.test(name))
const source = Object.fromEntries(files.map((name) => [name, readFileSync(name, 'utf8')]))
const code = Object.entries(source).filter(([name]) => name.endsWith('.js') || name.endsWith('.jsx'))
const withMatch = (entries, pattern) => entries.filter(([, text]) => pattern.test(text)).map(([name]) => name)

describe('design rules', () => {
  it('imports glisse only in the shared wrappers', () => {
    expect(withMatch(code, /from 'glisse/).filter((name) => !name.startsWith('src/components/common/'))).toEqual([])
  })

  it('never marks page content as a glass backdrop and never blurs by hand', () => {
    expect(withMatch(Object.entries(source), /data-glisse-backdrop/)).toEqual([])
    expect(withMatch(code, /backdropFilter|backdrop-blur/)).toEqual([])
  })

  it('uses only custom properties that exist', () => {
    const all = Object.values(source).join('\n')
    const defined = new Set([...all.matchAll(/['"]?(--[\w-]+)['"]?\]?\s*:/g)].map((m) => m[1]))
    const used = new Set([...all.matchAll(/var\((--[\w-]+)\s*\)/g)].map((m) => m[1]))
    expect([...used].filter((name) => !defined.has(name)).sort()).toEqual([])
  })

  it('takes verdict colours from the one map', () => {
    const old = /#a855f7|#22c55e|#ef4444|#f59e0b|rgba\(\s*(?:239,\s*68,\s*68|34,\s*197,\s*94|168,\s*85,\s*247)/i
    // Highlights painted on the PDF itself stay fixed: the page is always white.
    const allowed = ['src/components/MainPanel/NativePdfViewer.jsx', 'src/components/MainPanel/StatusSection.jsx',
      'src/utils/statusColors.js']
    expect(withMatch(code, old).filter((name) => !allowed.includes(name))).toEqual([])
  })

  it('asks with the app’s own dialogs', () => {
    expect(withMatch(code, /window\.(confirm|alert|prompt)\(|(^|[^.\w])alert\(/m)).toEqual([])
  })

  it('does not load the PDF engine or three.js with the first page', () => {
    const seen = new Set()
    const reached = new Set()
    const visit = (name) => {
      if (seen.has(name) || !source[name]) return
      seen.add(name)
      for (const [, target] of source[name].matchAll(/^\s*(?:import|export)\s[^'"]*?['"]([^'"]+)['"]/gm)) {
        if (!target.startsWith('.')) { reached.add(target); continue }
        const base = normalize(join(dirname(name), target))
        visit([base, `${base}.js`, `${base}.jsx`, `${base}/index.js`, `${base}/index.jsx`].find((x) => source[x]))
      }
    }
    visit('src/main.jsx')
    expect(seen.size).toBeGreaterThan(40)
    expect([...reached].filter((name) => /pdfjs|three|force-graph/.test(name))).toEqual([])
  })
})
