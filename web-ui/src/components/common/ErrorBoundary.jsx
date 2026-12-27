import { Component } from 'react'
import { logger } from '../../utils/logger'
import { crashReportToText, reportCrash } from '../../utils/crashReporter'

/**
 * App-level error boundary. A render-time crash in any component (a
 * rules-of-hooks violation, a malformed API payload, etc.) used to unmount the
 * entire React tree and leave a blank window. This catches it, shows a
 * recoverable fallback instead, records the error for the diagnostics
 * report, and saves a local crash report (with the component stack) through
 * the backend — so one bad render can never blank the whole app again.
 */
export default class ErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { error: null, crashSaved: false, crashReport: null, copied: false }
    this._mounted = false
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidMount() { this._mounted = true }

  componentWillUnmount() { this._mounted = false }

  componentDidCatch(error, info) {
    logger.error('ErrorBoundary', 'Render error caught', error?.message || error, info?.componentStack)
    try {
      reportCrash({ kind: 'react', error, componentStack: info?.componentStack })
        .then((res) => {
          if (!this._mounted || !res) return
          this.setState({
            crashSaved: !!res.saved,
            // Prefer the saved (server-redacted) report; fall back to what we sent.
            crashReport: res.report || res.payload || null,
          })
        })
        .catch(() => { /* reportCrash never rejects; belt and braces */ })
    } catch { /* reporting must never break the fallback screen */ }
  }

  handleReset = () => this.setState({ error: null, crashSaved: false, crashReport: null, copied: false })

  handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(crashReportToText(this.state.crashReport))
      this.setState({ copied: true })
      setTimeout(() => { if (this._mounted) this.setState({ copied: false }) }, 1500)
    } catch { /* clipboard unavailable */ }
  }

  render() {
    if (!this.state.error) return this.props.children
    const card = {
      maxWidth: 460, padding: 24, borderRadius: 12,
      background: 'var(--color-surface)', border: '1px solid var(--color-border)',
    }
    return (
      <div style={{
        minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24,
        background: 'var(--color-bg-primary)', color: 'var(--color-text-primary)',
      }}>
        <div style={card}>
          <h1 className="rc-paper-title" style={{ marginBottom: 8 }}>Something went wrong</h1>
          <p style={{ fontSize: 13, color: 'var(--color-text-muted)', lineHeight: 1.5, marginBottom: 16 }}>
            A part of the app hit an unexpected error. Your checks are saved. Try again, or reload the window.
          </p>
          <pre style={{
            fontSize: 11, textAlign: 'left', overflow: 'auto', maxHeight: 120, padding: 8, borderRadius: 8,
            background: 'var(--color-bg-primary)', border: '1px solid var(--color-border)',
            color: 'var(--color-error)', marginBottom: 16, whiteSpace: 'pre-wrap',
          }}>{String(this.state.error?.message || this.state.error)}</pre>
          {this.state.crashSaved && (
            <p data-testid="crash-saved" style={{ fontSize: 12, color: 'var(--color-text-muted)', marginBottom: 12 }}>
              A crash report was saved on this computer (Settings, General, Crash reports). Nothing was sent anywhere.
            </p>
          )}
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            <button type="button" onClick={this.handleReset} className="rc-btn rc-btn-form rc-btn-primary rc-control">
              Try again
            </button>
            <button type="button" onClick={() => window.location.reload()} className="rc-btn rc-btn-form rc-btn-outline rc-control">
              Reload
            </button>
            {this.state.crashReport && (
              <button type="button" onClick={this.handleCopy} className="rc-btn rc-btn-form rc-btn-outline rc-control"
                title="Copy the redacted crash report to paste into a bug report">
                {this.state.copied ? 'Copied' : 'Copy report'}
              </button>
            )}
          </div>
        </div>
      </div>
    )
  }
}
