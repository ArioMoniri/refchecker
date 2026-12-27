import { Component, Suspense, createElement, lazy, useState } from 'react'
import Notice from './Notice'
import { Spinner } from './Icon'

class ChunkBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  render() {
    if (!this.state.error) return this.props.children
    // Only a failed download is retried here. Anything thrown by the panel
    // itself goes on to the app's own boundary, which files a crash report.
    if (!isChunkError(this.state.error)) throw this.state.error
    return this.props.fallback(() => { this.setState({ error: null }); this.props.onRetry() })
  }
}

function isChunkError(error) {
  return !!error?.isChunkError
}

/**
 * Load a heavy panel on first use.
 *
 * A failed `lazy` keeps failing for as long as the object lives, so "Retry"
 * swaps in a new one. The returned component has `preload()` for hover/focus.
 *
 * @param {() => Promise<{default: React.ComponentType}>} load
 * @param {{ overlay?: boolean }} options  overlay: show the wait and the error
 *   as a card above the page instead of in place.
 */
export default function lazyPanel(load, { overlay = false } = {}) {
  const guarded = () => load().catch((cause) => {
    const error = new Error('This part of the app did not load')
    error.isChunkError = true
    error.cause = cause
    throw error
  })

  function LazyPanel(props) {
    const [Panel, setPanel] = useState(() => lazy(guarded))
    const wrap = (node) => (overlay ? <div className="rc-lazy-overlay">{node}</div> : <div className="rc-lazy-inline">{node}</div>)
    return (
      <ChunkBoundary
        onRetry={() => setPanel(() => lazy(guarded))}
        fallback={(retry) => wrap(
          <Notice
            tone="error"
            title="This panel did not load"
            action={<button type="button" className="rc-btn rc-btn-outline rc-control" onClick={retry}>Retry</button>}
          >
            Check your connection and try again.
          </Notice>,
        )}
      >
        <Suspense fallback={wrap(<span role="status" className="rc-lazy-wait"><Spinner /> Loading</span>)}>
          {createElement(Panel, props)}
        </Suspense>
      </ChunkBoundary>
    )
  }
  LazyPanel.preload = () => { load().catch(() => { /* the real load reports it */ }) }
  return LazyPanel
}
