import { useCallback, useEffect, useRef, useState } from 'react'
import { copyToClipboard } from '../utils/formatters'

/**
 * Copy text and say whether it worked. `label(key, idle)` is the wording for
 * the button that was used; it goes back to `idle` after a moment.
 */
export default function useCopy() {
  const [last, setLast] = useState(null)
  const timer = useRef(null)
  useEffect(() => () => clearTimeout(timer.current), [])

  const copy = useCallback(async (text, key = true) => {
    const ok = await copyToClipboard(text)
    clearTimeout(timer.current)
    setLast({ key, ok })
    timer.current = setTimeout(() => setLast(null), ok ? 1500 : 6000)
    return ok
  }, [])

  const label = (idle, key = true) => {
    if (last?.key !== key) return idle
    return last.ok ? 'Copied' : 'Could not copy'
  }
  return { copy, label, last }
}
