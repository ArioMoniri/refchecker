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
      maxWidth: 460, textAlign: 'center', padding: 24, borderRadius: 12,
      background: 'var(--color-bg-secondary, #161b22)', border: '1px solid var(--color-border, #30363d)',
    }
    const btn = {
      padding: '8px 14px', borderRadius: 8, fontSize: 13, fontWeight: 600, cursor: 'pointer',
    }
    const secondaryBtn = {
      ...btn, background: 'transparent', color: 'var(--color-text-secondary, #c9d1d9)',
      border: '1px solid var(--color-border, #30363d)',
    }
    return (
      <div style={{
        minHeight: '100vh', display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24,
        background: 'var(--color-bg-primary, #0d1117)', color: 'var(--color-text-primary, #e6edf3)',
      }}>
        <div style={card}>
          <div style={{ fontSize: 17, fontWeight: 700, marginBottom: 8 }}>Something went wrong</div>
          <p style={{ fontSize: 13, color: 'var(--color-text-muted, #8b949e)', lineHeight: 1.5, marginBottom: 16 }}>
            A part of the app hit an unexpected error. Your checks are saved — try again, or reload the window.
          </p>
          <pre style={{
            fontSize: 11, textAlign: 'left', overflow: 'auto', maxHeight: 120, padding: 8, borderRadius: 8,
            background: 'var(--color-bg-primary, #0d1117)', border: '1px solid var(--color-border, #30363d)',
            color: 'var(--color-error, #ef4444)', marginBottom: 16, whiteSpace: 'pre-wrap',
          }}>{String(this.state.error?.message || this.state.error)}</pre>
          {this.state.crashSaved && (
            <p data-testid="crash-saved" style={{ fontSize: 12, color: 'var(--color-text-muted, #8b949e)', marginBottom: 12 }}>
              A crash report was saved on this computer (Settings → Crash reports). Nothing was sent anywhere.
            </p>
          )}
          <div style={{ display: 'flex', gap: 8, justifyContent: 'center', flexWrap: 'wrap' }}>
            <button type="button" onClick={this.handleReset}
              style={{ ...btn, background: 'var(--color-accent, #10b981)', color: '#fff', border: 'none' }}>
              Try again
            </button>
            <button type="button" onClick={() => window.location.reload()} style={secondaryBtn}>
              Reload
            </button>
            {this.state.crashReport && (
              <button type="button" onClick={this.handleCopy} style={secondaryBtn}
                title="Copy the redacted crash report to paste into a bug report">
                {this.state.copied ? '✓ Copied' : 'Copy report'}
              </button>
            )}
          </div>
        </div>
      </div>
    )
  }
}
