import { useMemo, useState } from 'react'
import CannotCheckList from '../common/CannotCheckList'
import lazyPanel from '../common/lazyPanel'

const DocumentViewer = lazyPanel(() => import('./DocumentViewer'), { overlay: true })

const muted = { color: 'var(--color-text-secondary)' }
const primary = { color: 'var(--color-text-primary)' }
const WARN = 'var(--color-warning)'
const QUIET = 'var(--color-text-secondary)'

const formatP = (p) => {
  if (typeof p !== 'number') return 'not reported'
  if (p === 0) return '< 1e-300'
  return p < 0.001 ? p.toExponential(1) : p.toFixed(3)
}
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`

/** One check: its name, its outcome in a few words, then the details. */
function Row({ title, outcome, color = QUIET, testId, children }) {
  return (
    <div className="py-2.5 border-t" style={{ borderColor: 'var(--color-border)' }} data-testid={testId}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3">
        <span className="text-sm font-medium" style={primary}>{title}</span>
        <span className="text-sm font-medium" style={{ color }}>{outcome}</span>
      </div>
      <div className="text-sm mt-0.5 space-y-1" style={muted}>{children}</div>
    </div>
  )
}

const traceWhere = (item) => {
  if (item.page) return `Page ${item.page}${item.hidden_link ? ' (in the link’s address, not printed)' : ''}`
  return item.line ? `Line ${item.line} of the extracted text` : 'Location unknown'
}

function Traces({ traces, onView }) {
  const items = Array.isArray(traces.items) ? traces.items : []
  const total = traces.total ?? items.length
  const outcome = {
    found: [`Found in ${plural(total, 'place')}`, WARN],
    check: [`${plural(total, 'place')} worth a look`, WARN],
    none: ['None found', QUIET],
  }[traces.status] || ['Not checked', QUIET]
  return (
    <Row title="Leftover chatbot text" outcome={outcome[0]} color={outcome[1]} testId="chatbot-traces">
      {traces.status === 'not_checkable' && <p>{traces.detail}</p>}
      {items.length > 0 && (
        <ul className="space-y-1.5">
          {items.map((item, i) => (
            <li key={i} className="rounded px-2 py-1.5" style={{ backgroundColor: 'var(--color-bg-tertiary)' }}>
              <div className="flex items-start justify-between gap-2">
                <span className="text-xs">
                  {traceWhere(item)} · {item.label}{item.level === 'check' ? ' (can have another cause)' : ''}
                </span>
                {onView && !item.hidden_link && (
                  <button
                    type="button"
                    className="text-xs font-medium flex-shrink-0"
                    style={{ color: 'var(--color-accent)' }}
                    onClick={() => onView(item)}
                  >
                    View in document
                  </button>
                )}
              </div>
              <div style={{ ...primary, overflowWrap: 'anywhere' }}>“{item.quote}”</div>
            </li>
          ))}
        </ul>
      )}
      {total > items.length && <p className="text-xs">And {total - items.length} more.</p>}
      {traces.quoted_skipped > 0 && (
        <p className="text-xs">{traces.quoted_skipped} more in quotation marks, not counted.</p>
      )}
      <p className="text-xs">{traces.note}</p>
    </Row>
  )
}

const CREDENTIAL_STATE = {
  trusted: 'Signature valid, signer confirmed',
  valid: 'Signature valid, signer not confirmed',
  invalid: 'Does not check out',
  unverified: 'Not validated',
}

function Credentials({ cc }) {
  const items = Array.isArray(cc.items) ? cc.items : []
  const images = cc.images || {}
  const outcome = !cc.available ? 'Not checked' : items.length ? `${items.length} found` : 'None found'
  return (
    <Row
      title="Content Credentials (signed origin notes)"
      outcome={outcome}
      color={items.some((i) => i.ai_use || i.earlier_ai_use) ? WARN : QUIET}
      testId="content-credentials"
    >
      {!cc.available && <p>{cc.detail}</p>}
      {items.map((item, i) => (
        <div key={i} className="rounded px-2 py-1.5" style={{ backgroundColor: 'var(--color-bg-tertiary)' }}>
          <div className="text-xs font-medium" style={{ color: item.state === 'invalid' ? 'var(--color-error)' : QUIET }}>
            {CREDENTIAL_STATE[item.state] || CREDENTIAL_STATE.unverified}
          </div>
          <div style={primary}>{item.text}</div>
        </div>
      ))}
      {cc.available && (
        <p className="text-xs">
          Checked: the PDF and {plural(images.checked || 0, 'JPEG picture')}.
          {images.not_checkable > 0 && ` ${plural(images.not_checkable, 'other picture')} cannot carry one, because making a PDF removes it.`}
        </p>
      )}
      <p className="text-xs">{cc.note}</p>
    </Row>
  )
}

function OpenAIPictures({ result }) {
  const outcome = {
    detected: ['Mark found', WARN],
    not_detected: ['None found', QUIET],
  }[result.status] || ['Not checked', QUIET]
  const marks = (result.items || []).flatMap((i) => (i.marks || []).map((m) => ({ ...m, page: i.page })))
  const left = [
    [result.too_small, 'too small'], [result.unreadable, 'unreadable'], [result.over_limit, 'over the limit'],
  ].filter(([n]) => n > 0).map(([n, why]) => `${n} ${why}`)
  return (
    <Row title={result.label || 'OpenAI marks in the pictures'} outcome={outcome[0]} color={outcome[1]} testId="openai-provenance">
      {result.detail && <p>{result.detail}</p>}
      {marks.map((m, i) => (
        <p key={i} style={primary}>
          Picture on page {m.page}: {m.type === 'synthid' ? 'SynthID watermark' : 'Content Credential'}
          {m.issuer ? ` from ${m.issuer}` : ''}
          {m.validation_state && m.validation_state !== 'trusted' ? ` (signature ${m.validation_state})` : ''}
        </p>
      ))}
      {result.checked > 0 && (
        <p className="text-xs">
          {plural(result.checked, 'picture')} checked{left.length ? `; not sent: ${left.join(', ')}` : ''}. The text was not sent.
        </p>
      )}
      <p className="text-xs">{result.note}</p>
    </Row>
  )
}

const KEYED_STATUS = {
  detected: ['Watermark detected', WARN],
  not_detected: ['Not detected', QUIET],
  not_checkable: ['Not checkable', QUIET],
}

function KeyedCheck({ check }) {
  const [outcome, color] = KEYED_STATUS[check.status] || KEYED_STATUS.not_checkable
  const profile = check.profile?.name
  return (
    <Row
      title={`${check.label}${profile ? ` · profile “${profile}”` : ''}`}
      outcome={outcome}
      color={color}
      testId={`watermark-check-${check.provider}`}
    >
      {check.status === 'not_checkable' ? (
        <p>{check.detail || check.reason}</p>
      ) : (
        <p>
          p = {formatP(check.p_value)} (threshold {check.alpha}) · mean g {check.mean_g} vs{' '}
          {check.expected_mean_g} expected · {check.scored_tokens} tokens scored
          {check.truncated ? ' (document truncated)' : ''}
        </p>
      )}
      {check.status === 'detected' && check.best_window?.excerpt && (
        <p className="text-xs">Strongest passage: “{check.best_window.excerpt}”</p>
      )}
      {check.status === 'not_detected' && (
        <p className="text-xs">
          This only rules out this key profile. It is not evidence the text was written by a person.
        </p>
      )}
    </Row>
  )
}

function Metadata({ meta, validated }) {
  const rows = [
    ['Creator tool', meta.creator || meta.xmp_creator_tool],
    ['Producer', meta.producer || meta.xmp_producer],
    ['Declared source type', meta.digital_source_type],
  ].filter(([, v]) => v)
  const mentions = meta.ai_tool_mentions || []
  const namesAi = mentions.length > 0 || meta.declares_algorithmic_source
  if (!meta.available) {
    return (
      <Row title="PDF metadata" outcome="Not checked" testId="watermark-pdf-metadata">
        <p>{meta.detail || meta.reason}</p>
      </Row>
    )
  }
  return (
    <Row
      title="PDF metadata"
      outcome={namesAi ? 'Names an AI tool' : 'No AI tool named'}
      color={namesAi ? WARN : QUIET}
      testId="watermark-pdf-metadata"
    >
      {rows.length === 0 && <p>No producer or creator recorded.</p>}
      {rows.map(([k, v]) => <p key={k}>{k}: <span style={primary}>{v}</span></p>)}
      {mentions.map((m, i) => (
        <p key={i}>Names an AI tool in {m.field}: <span style={primary}>{m.value}</span></p>
      ))}
      {/* Results stored before credentials were validated. */}
      {meta.c2pa?.present && !validated && (
        <p>A C2PA manifest marker is present (its signature was not validated).</p>
      )}
      <p className="text-xs">{meta.note}</p>
    </Row>
  )
}

/** AI marks and leftover chatbot text for one document: what was checked, what
 * was found, and what cannot be checked and why. */
export default function WatermarkPanel({ result, checkId }) {
  const [focus, setFocus] = useState(null)
  const traces = result?.chatbot_traces
  const spans = useMemo(() => (traces?.items || [])
    .filter((i) => !i.hidden_link)
    .map((i, n) => ({
      item: i,
      span: { quote: i.quote.replace(/^…/, ''), refId: `trace:${n}`, kind: 'ai', reason: i.label },
    })), [traces])
  if (!result) return null
  const checks = Array.isArray(result.checks) ? result.checks : []
  return (
    <section className="rc-card p-4" aria-label="AI marks and chatbot traces" data-testid="watermark-panel">
      <h3 className="rc-section-title mb-1">
        AI marks &amp; chatbot traces <span className="text-xs font-normal" style={muted}>advisory</span>
      </h3>
      {traces && (
        <Traces
          traces={traces}
          onView={checkId != null ? (item) => setFocus(spans.findIndex((s) => s.item === item)) : null}
        />
      )}
      {result.content_credentials && <Credentials cc={result.content_credentials} />}
      {result.openai_provenance && <OpenAIPictures result={result.openai_provenance} />}
      {checks.map((c) => <KeyedCheck key={c.provider} check={c} />)}
      {result.pdf_metadata && <Metadata meta={result.pdf_metadata} validated={!!result.content_credentials} />}
      {result.cannot_check?.length > 0 && (
        <div className="py-2.5 border-t" style={{ borderColor: 'var(--color-border)' }}>
          <CannotCheckList rows={result.cannot_check} />
        </div>
      )}
      {result.disclaimer && <p className="text-xs mt-1" style={muted}>{result.disclaimer}</p>}
      {focus != null && focus >= 0 && (
        <DocumentViewer
          checkId={checkId}
          spans={spans.map((s) => s.span)}
          focusSpanIndex={focus}
          onClose={() => setFocus(null)}
        />
      )}
    </section>
  )
}
