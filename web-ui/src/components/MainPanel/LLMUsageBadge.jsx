import { useEffect, useState } from 'react'
import { getLLMUsage } from '../../utils/api'
import { formatCost, formatTokens, usageState } from '../../utils/usageFormat'
import { useEscapeLayer } from '../common/layers'

/**
 * Per-check LLM token + cost chip for the Summary header: `LLM 2.4K tok est. $0.015`.
 *
 * Starts at 0 on every new check_id (the backend accumulator fires
 * `usage_tracker.reset(check_id)` at the top of each `check_paper`). Hover,
 * focus or click opens a breakdown by flow, plus a by-model split when the
 * cascade used more than one.
 *
 * Polls while the check runs so the number ticks up, then for one more minute,
 * then only when something spends tokens (`refchecker:usage-changed`).
 */
const RUNNING_INTERVAL = 1_500
const SETTLED_INTERVAL = 8_000
const SETTLED_FOR = 60_000

const FLOW_LABEL = {
  extract: 'Reference extraction',
  verify: 'Reference verification',
  hallucination: 'Hallucination check',
  suggest: 'Suggested alternatives',
  graph: 'Citation graph',
  reverify: 'Re-verify',
  context: 'Inline citation contexts',
  ai_detection: 'AI-generated-text detection',
  chat: 'Chat with article',
  summarize: 'Article summary',
  claims: 'Citation check',
  other: 'Other LLM calls',
}

const tokensOf = (v) => (v?.input_tokens || 0) + (v?.output_tokens || 0)
const breakdown = (group) => Object.entries(group || {})
  .filter(([, v]) => tokensOf(v) > 0)
  .sort((a, b) => (b[1].cost_usd || 0) - (a[1].cost_usd || 0))

export default function LLMUsageBadge({ checkId, isComplete }) {
  const [usage, setUsage] = useState(null)
  const [failed, setFailed] = useState(false)
  const [open, setOpen] = useState(false)
  const valid = !!checkId && checkId !== -1

  useEffect(() => {
    setUsage(null)
    setFailed(false)
  }, [checkId])

  useEffect(() => {
    if (!valid) return undefined
    let cancelled = false
    let busy = false
    let again = false
    const fetchUsage = async () => {
      // One request at a time; a change during a request is fetched after it.
      if (busy) { again = true; return }
      busy = true
      try {
        const res = await getLLMUsage(checkId)
        if (!cancelled) { setUsage(res?.data || null); setFailed(!res?.data) }
      } catch {
        // Keep the last good value, if there is one.
        if (!cancelled) setFailed(true)
      } finally {
        busy = false
        if (again && !cancelled) { again = false; fetchUsage() }
      }
    }
    fetchUsage()
    const started = Date.now()
    const id = setInterval(() => {
      if (isComplete && Date.now() - started > SETTLED_FOR) { clearInterval(id); return }
      if (!document.hidden) fetchUsage()
    }, isComplete ? SETTLED_INTERVAL : RUNNING_INTERVAL)
    window.addEventListener('refchecker:usage-changed', fetchUsage)
    return () => {
      cancelled = true
      clearInterval(id)
      window.removeEventListener('refchecker:usage-changed', fetchUsage)
    }
  }, [checkId, isComplete, valid])

  useEscapeLayer(open, () => setOpen(false))

  if (!valid) return null

  const state = usageState(usage, failed)
  const totalTokens = tokensOf(usage)
  const flows = breakdown(usage?.by_flow)
  const models = breakdown(usage?.by_model)

  return (
    <span
      className="relative inline-flex"
      onMouseLeave={() => setOpen(false)}
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOpen(false) }}
    >
      <button
        type="button"
        className="rc-usage tabular-nums"
        aria-expanded={open}
        onMouseEnter={() => setOpen(true)}
        onClick={() => setOpen(true)}
        onFocus={() => setOpen(true)}
      >
        <span>LLM</span>
        {state === 'unavailable' ? <span>usage not available</span> : <span>{formatTokens(totalTokens)} tok</span>}
        {state === 'priced' && <><span>est.</span><span>{formatCost(usage.cost_usd)}</span></>}
        {state === 'unpriced' && <span>Cost unknown</span>}
      </button>

      {open && (
        <div className="rc-popover" style={{ width: 288 }}>
          <p>
            {state === 'loading' && 'Loading usage.'}
            {state === 'unavailable' && 'No usage could be read for this check.'}
            {state === 'none' && (isComplete
              ? 'No LLM usage is recorded for this check. Usage from before the server last started is not kept.'
              : 'No LLM call has been recorded yet.')}
            {(state === 'priced' || state === 'unpriced') && (
              <>{totalTokens.toLocaleString()} tokens ({(usage.input_tokens || 0).toLocaleString()} in, {(usage.output_tokens || 0).toLocaleString()} out) in {usage.calls || 0} {usage.calls === 1 ? 'call' : 'calls'}.</>
            )}
          </p>
          {flows.length > 0 && (
            <dl className="rc-popover-rows">
              <div className="rc-popover-head">By step</div>
              {flows.map(([flow, v]) => (
                <div key={flow}>
                  <dt>{FLOW_LABEL[flow] || flow}</dt>
                  <dd>{formatTokens(tokensOf(v))} · <span>{formatCost(v.cost_usd)}</span></dd>
                </div>
              ))}
            </dl>
          )}
          {models.length > 1 && (
            <dl className="rc-popover-rows">
              <div className="rc-popover-head">By model</div>
              {models.map(([model, v]) => (
                <div key={model}>
                  <dt style={{ wordBreak: 'break-all' }}>{model}</dt>
                  <dd><span>{formatCost(v.cost_usd)}</span></dd>
                </div>
              ))}
            </dl>
          )}
          {(state === 'priced' || state === 'unpriced') && (
            <p className="rc-hint mt-2">
              Costs are estimates from a built-in price table, which can lag behind the provider. A model without its own row is priced at a generic rate. Check your provider's bill for the real amount.
            </p>
          )}
        </div>
      )}
    </span>
  )
}
