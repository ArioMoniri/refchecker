import { useEffect, useState } from 'react'
import { scanCitations } from '../../utils/api'
import { useConfigStore } from '../../stores/useConfigStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { errorText } from './citationCheck'

/** Counts, model and limits before the first run. The scan is free: no model is called. */
export default function ClaimStartForm({ checkId, defaults, starting, onStart, onShowBlocked }) {
  const config = useConfigStore((s) => s.getSelectedExtractionConfig?.() || s.getSelectedConfig?.() || null)
  const openSettings = useSettingsStore((s) => s.openSettings)
  const [scan, setScan] = useState({ loading: true, data: null, error: null })
  const [limit, setLimit] = useState(String(defaults.max_claims))
  const [spend, setSpend] = useState('')
  const [tokens, setTokens] = useState('')
  const provider = config?.provider || undefined
  const model = config?.model || undefined

  useEffect(() => {
    let alive = true
    scanCitations(checkId, { provider, model })
      .then((response) => { if (alive) setScan({ loading: false, data: response.data, error: null }) })
      .catch((error) => { if (alive) setScan({ loading: false, data: null, error: errorText(error, 'The paper could not be read. Try again.') }) })
    return () => { alive = false }
  }, [checkId, provider, model])

  const { data } = scan
  const blocked = data?.references_need_file || 0
  const readable = (data?.references_cited || 0) - blocked
  const count = Number(limit)
  const valid = Number.isInteger(count) && count >= 1 && count <= defaults.max_claims_limit
  if (scan.loading) return <p className="cc-section cc-secondary">Reading the paper</p>
  if (scan.error) return <p className="cc-section" role="alert">{scan.error}</p>
  if (data.abstained) return <p className="cc-section">{data.reason_text}</p>
  if (!data.claims_at_least) return <p className="cc-section">No in-text citation could be matched to the reference list, so there are no claims to check.</p>

  return (
    <form
      className="cc-section"
      style={{ display: 'grid', gap: 12 }}
      onSubmit={(event) => {
        event.preventDefault()
        if (!config || !valid || !readable) return
        onStart({ max_claims: count, ...(Number(spend) > 0 ? { max_usd: Number(spend) } : {}), ...(Number(tokens) > 0 ? { max_tokens: Number(tokens) } : {}) })
      }}
    >
      <div>
        <h2 style={{ margin: 0, fontSize: 16, fontWeight: 600 }}>Check claims against their sources</h2>
        <p>
          {`Found ${data.sentences} ${data.sentences === 1 ? 'sentence' : 'sentences'} citing ${data.references_cited} ${data.references_cited === 1 ? 'reference' : 'references'}. `}
          Each is split into short claims, and each claim is compared with the source.
        </p>
        {blocked > 0 && (
          <p style={{ marginTop: 8 }}>
            {readable
              ? `For ${readable} of them, open-access text is looked up during the check. The other ${blocked} ${blocked === 1 ? 'was' : 'were'} not matched to a published record, so no text is fetched for ${blocked === 1 ? 'it' : 'them'} and no model is asked. `
              : 'None of them was matched to a published record, so no text is fetched and no claim can be checked yet. '}
            <button type="button" className="cc-link" onClick={onShowBlocked}>{`Upload the full text for ${blocked === 1 ? 'it' : 'these references'}`}</button>
          </p>
        )}
        {data.numbering_text && <p className="cc-small cc-secondary" style={{ marginTop: 8 }}>{data.numbering_text}</p>}
      </div>
      {config ? (
        <p>
          {`Uses ${config.provider} ${config.model || 'with its default model'}. `}
          <button type="button" className="cc-link" onClick={() => openSettings('LLM')}>Change model</button>
        </p>
      ) : (
        <div>
          <p>Checking claims needs a language model. Add one in Settings.</p>
          <button type="button" className="cc-button" onClick={() => openSettings('LLM')}>Open Settings</button>
        </div>
      )}
      <div>
        <div className="cc-field">
          <label htmlFor="cc-limit">Check at most</label>
          <input id="cc-limit" className="cc-input" type="number" min="1" max={defaults.max_claims_limit} value={limit} onChange={(event) => setLimit(event.target.value)} aria-describedby="cc-limit-hint" />
          <span>claims</span>
        </div>
        <p id="cc-limit-hint" className="cc-small cc-secondary">
          {valid ? 'In document order. You can continue afterwards.' : `Enter a number from 1 to ${defaults.max_claims_limit}.`}
        </p>
      </div>
      <details>
        <summary style={{ cursor: 'pointer', fontSize: 13 }}>More options</summary>
        <div className="cc-field" style={{ marginTop: 8 }}>
          <label htmlFor="cc-tokens">Stop at</label>
          <input id="cc-tokens" className="cc-input" type="number" min="1" value={tokens} onChange={(event) => setTokens(event.target.value)} />
          <span>tokens</span>
        </div>
        {data.price_known && (
          <div className="cc-field" style={{ marginTop: 8 }}>
            <label htmlFor="cc-spend">Stop at an estimated cost of</label>
            <input id="cc-spend" className="cc-input" type="number" min="0" step="0.01" value={spend} onChange={(event) => setSpend(event.target.value)} />
            <span>US dollars</span>
          </div>
        )}
      </details>
      <p className="cc-small cc-secondary">
        {config?.provider === 'vllm'
          ? 'Runs on your local model.'
          : 'Sentences from the paper and passages from the sources are sent to this provider.'}
        {' Token use and cost appear while it runs.'}
      </p>
      <p className="cc-small cc-secondary">
        Results come from a language model, which can err in both directions. Read the quoted passage before you act on one.
      </p>
      <div>
        <button type="submit" className="cc-button cc-button-main" disabled={!config || !valid || !readable || starting}>{starting ? 'Starting' : 'Check claims'}</button>
      </div>
    </form>
  )
}
