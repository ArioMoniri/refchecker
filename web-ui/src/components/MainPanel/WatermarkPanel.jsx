const muted = { color: 'var(--color-text-secondary)' }
const primary = { color: 'var(--color-text-primary)' }

const STATUS = {
  detected: { label: 'Watermark detected', color: 'var(--color-warning, #f59e0b)' },
  not_detected: { label: 'Not detected', color: 'var(--color-text-secondary)' },
  not_checkable: { label: 'Not checkable', color: 'var(--color-text-secondary)' },
}

const formatP = (p) => {
  if (typeof p !== 'number') return '—'
  if (p === 0) return '< 1e-300'
  return p < 0.001 ? p.toExponential(1) : p.toFixed(3)
}

function CheckRow({ check }) {
  const status = STATUS[check.status] || STATUS.not_checkable
  const profile = check.profile?.name
  return (
    <div className="py-2" data-testid={`watermark-check-${check.provider}`}>
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="font-medium" style={{ color: status.color }}>{status.label}</span>
        <span className="text-sm" style={primary}>
          {check.label}{profile ? ` · profile “${profile}”` : ''}
        </span>
      </div>
      {check.status === 'not_checkable' ? (
        <p className="text-sm mt-0.5" style={muted}>{check.detail || check.reason}</p>
      ) : (
        <p className="text-sm mt-0.5" style={muted}>
          p = {formatP(check.p_value)} (threshold {check.alpha}) · mean g {check.mean_g} vs{' '}
          {check.expected_mean_g} expected · {check.scored_tokens} tokens scored
          {check.truncated ? ' (document truncated)' : ''}
        </p>
      )}
      {check.status === 'detected' && check.best_window?.excerpt && (
        <p className="text-xs mt-1 italic" style={muted}>Strongest passage: “{check.best_window.excerpt}”</p>
      )}
      {check.status === 'not_detected' && (
        <p className="text-xs mt-1" style={muted}>
          This only rules out this key profile. It is not evidence the text was written by a person.
        </p>
      )}
    </div>
  )
}

function Metadata({ meta }) {
  if (!meta.available) {
    return <p className="text-sm" style={muted}>PDF metadata: not available — {meta.detail || meta.reason}</p>
  }
  const rows = [
    ['Creator tool', meta.creator || meta.xmp_creator_tool],
    ['Producer', meta.producer || meta.xmp_producer],
    ['Declared source type', meta.digital_source_type],
  ].filter(([, v]) => v)
  return (
    <div data-testid="watermark-pdf-metadata">
      <div className="text-sm font-medium" style={primary}>PDF metadata</div>
      {rows.length === 0 && <p className="text-sm" style={muted}>No producer or creator recorded.</p>}
      {rows.map(([k, v]) => (
        <p key={k} className="text-sm" style={muted}>{k}: <span style={primary}>{v}</span></p>
      ))}
      {(meta.ai_tool_mentions || []).map((m, i) => (
        <p key={i} className="text-sm" style={muted}>Names an AI tool in {m.field}: <span style={primary}>{m.value}</span></p>
      ))}
      {meta.c2pa?.present && (
        <p className="text-sm" style={muted}>A C2PA manifest marker is present (its signature was not validated).</p>
      )}
      <p className="text-xs mt-1" style={muted}>{meta.note}</p>
    </div>
  )
}

/** Results of the opt-in watermark / provenance checks for one document. */
export default function WatermarkPanel({ result }) {
  if (!result) return null
  const checks = Array.isArray(result.checks) ? result.checks : []
  const notChecked = Array.isArray(result.not_checked) ? result.not_checked : []
  return (
    <section
      className="rounded-lg border p-4 mb-4"
      style={{ borderColor: 'var(--color-border)', backgroundColor: 'var(--color-bg-secondary)' }}
      aria-label="Watermark and provenance"
      data-testid="watermark-panel"
    >
      <h3 className="font-semibold mb-1" style={primary}>Watermark &amp; provenance <span className="text-xs font-normal" style={muted}>advisory</span></h3>
      {checks.map((c) => <CheckRow key={c.provider} check={c} />)}
      {result.pdf_metadata && <div className="py-2"><Metadata meta={result.pdf_metadata} /></div>}
      {notChecked.length > 0 && (
        <p className="text-xs mt-1" style={muted}>
          Not checked: {notChecked.map((n) => n.label).join(', ')} — {notChecked[0].reason}.
        </p>
      )}
      {result.disclaimer && <p className="text-xs mt-2" style={muted}>{result.disclaimer}</p>}
    </section>
  )
}
