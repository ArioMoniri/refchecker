import { Component, useLayoutEffect, useRef, useState } from 'react'
import { Glass } from 'glisse'
import { currentGlassMode } from '../../utils/appearance'
import { refracts } from './glassPolicy'

/** If the glass engine throws, keep the plain surface: chrome must never disappear with it. */
class GlassBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false }
  }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? null : this.props.children
  }
}

/**
 * The glass itself, laid behind a piece of chrome.
 *
 * It is an empty layer next to the content, not a wrapper around it. A wrapper
 * with `backdrop-filter` becomes the containing block for fixed children and
 * hides the page from any glass nested in it, so a menu opened from a glass bar
 * would be misplaced and grey. As a sibling it does neither, and it stays out
 * of the accessibility tree.
 *
 * The parent supplies position, radius and a solid background for the fallback.
 */
export default function GlassSurface({ kind = 'bar' }) {
  const probe = useRef(null)
  const [bend, setBend] = useState(kind === 'control')

  useLayoutEffect(() => {
    const el = probe.current
    if (!el) return
    const { width, height } = el.getBoundingClientRect()
    setBend(refracts({ mode: currentGlassMode(), kind, width, height }))
  }, [kind])

  return (
    <span
      ref={probe}
      className="rc-glass-layer"
      aria-hidden="true"
      data-glisse-refraction={bend ? 'on' : 'off'}
    >
      <GlassBoundary>
        <Glass className="rc-glass" />
      </GlassBoundary>
    </span>
  )
}
