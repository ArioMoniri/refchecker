import { useEffect, useState } from 'react'
import { VERDICTS } from '../utils/verdicts'

function resolve(value) {
  const name = /^var\((--[\w-]+)\)$/.exec(value)?.[1]
  if (!name) return value
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || '#5d6b66'
}

function read() {
  return Object.fromEntries(Object.entries(VERDICTS).map(([key, v]) => [key, resolve(v.color)]))
}

/**
 * The verdict colours as plain colour strings, for canvas and WebGL, which
 * cannot read CSS variables. Follows a theme change while mounted.
 */
export function useVerdictPaint() {
  const [paint, setPaint] = useState(read)
  useEffect(() => {
    const observer = new MutationObserver(() => setPaint(read()))
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-theme'] })
    return () => observer.disconnect()
  }, [])
  return paint
}
