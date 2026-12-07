import { useEffect, useState } from 'react'
import { useWatermarkStore } from '../../stores/useWatermarkStore'

const muted = { color: 'var(--color-text-secondary)' }
const primary = { color: 'var(--color-text-primary)' }
const border = { borderColor: 'var(--color-border)' }

const PROFILE_PLACEHOLDER = `{
  "name": "my-lab-model",
  "tokenizer": "org/model-id",
  "keys": [654, 400, 836, ...],
  "ngram_len": 5
}`

/**
 * Settings block for the opt-in watermark / provenance checks.
 *
 * Deliberately blunt about scope: the only watermark test that can run is the
 * one for keys the user supplies. The vendor detectors are listed so that the
 * gap is visible, never selectable.
 */
export default function WatermarkSettings({ canManage = true }) {
  const wm = useWatermarkStore()
  const [adding, setAdding] = useState(false)
  const [draft, setDraft] = useState('')

  useEffect(() => { wm.fetchProviders() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const vendors = wm.providers.filter((p) => !p.available)

  const submit = async () => {
    if (await wm.saveProfile(draft)) {
      setDraft('')
      setAdding(false)
    }
  }

  return (
    <div className="pt-3 mt-1 border-t space-y-3" style={border} data-testid="watermark-settings">
      <div>
        <div className="font-medium" style={primary}>Watermark &amp; provenance</div>
        <p className="text-sm mt-1" style={muted}>
          A text watermark can only be tested with the keys it was made with. RefChecker can
          test for a SynthID-Text watermark from <strong>a model you run with your own keys</strong>.
          It <strong>cannot</strong> check text from Gemini, Claude, ChatGPT or other hosted models,
          and “not detected” never means a text was written by a person.
        </p>
      </div>

      {/* Keyed SynthID-Text profile */}
      <div>
        <label className="block text-sm font-medium mb-1" style={primary} htmlFor="wm-profile">
          SynthID-Text key profile
        </label>
        <select
          id="wm-profile"
          value={wm.profile}
          onChange={(e) => wm.setProfile(e.target.value)}
          className="w-full rounded border px-2 py-1 text-sm"
          style={{ ...border, backgroundColor: 'var(--color-bg-primary)', ...primary }}
        >
          <option value="">Off — don’t test for a watermark</option>
          {wm.profiles.map((p) => (
            <option key={p.name} value={p.name}>
              {p.name} — {p.tokenizer} ({p.depth} keys, n-gram {p.ngram_len})
            </option>
          ))}
        </select>
        {wm.profiles.length === 0 && wm.loaded && (
          <p className="text-xs mt-1" style={muted}>No key profiles stored on this server yet.</p>
        )}

        {canManage && (
          <div className="mt-2 flex flex-wrap gap-2">
            <button
              type="button"
              className="text-xs px-2 py-1 rounded border"
              style={{ ...border, ...primary }}
              onClick={() => setAdding(!adding)}
            >
              {adding ? 'Cancel' : 'Add a key profile'}
            </button>
            {wm.profile && (
              <button
                type="button"
                className="text-xs px-2 py-1 rounded border"
                style={{ ...border, color: 'var(--color-error, #ef4444)' }}
                disabled={wm.busy}
                onClick={() => wm.removeProfile(wm.profile)}
              >
                Remove “{wm.profile}”
              </button>
            )}
          </div>
        )}

        {adding && (
          <div className="mt-2">
            <textarea
              aria-label="Key profile JSON"
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
              placeholder={PROFILE_PLACEHOLDER}
              rows={6}
              spellCheck={false}
              className="w-full rounded border p-2 text-xs font-mono"
              style={{ ...border, backgroundColor: 'var(--color-bg-primary)', ...primary }}
            />
            <p className="text-xs mt-1" style={muted}>
              The tokenizer must be the watermarked model’s. Keys are stored on the server and are
              never shown again.
            </p>
            <button
              type="button"
              className="mt-1 text-xs px-2 py-1 rounded"
              style={{ backgroundColor: 'var(--color-accent, #3b82f6)', color: 'white', opacity: (wm.busy || !draft.trim()) ? 0.5 : 1 }}
              disabled={wm.busy || !draft.trim()}
              onClick={submit}
            >
              {wm.busy ? 'Saving…' : 'Save profile'}
            </button>
          </div>
        )}
      </div>

      {/* Vendor detectors: shown, never selectable */}
      {vendors.length > 0 && (
        <div>
          <div className="text-sm font-medium mb-1" style={primary}>Not available</div>
          <ul className="space-y-1">
            {vendors.map((p) => (
              <li key={p.key} className="text-xs flex items-start gap-2" style={muted}>
                <input type="checkbox" disabled checked={false} readOnly aria-label={p.label} style={{ marginTop: 2 }} />
                <span>
                  <span style={primary}>{p.label}</span> — {p.reason}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}

      {/* PDF provenance metadata */}
      <label className="flex items-start justify-between gap-3">
        <span>
          <span className="text-sm font-medium" style={primary}>Read PDF provenance metadata</span>
          <span className="block text-xs" style={muted}>
            Reports the producing tool, any declared source type and whether a C2PA manifest is
            embedded. This metadata is easily removed or forged, so it is context, not evidence.
          </span>
        </span>
        <input
          type="checkbox"
          aria-label="Read PDF provenance metadata"
          checked={wm.provenanceMetadata}
          onChange={(e) => wm.setProvenanceMetadata(e.target.checked)}
          style={{ width: 18, height: 18, accentColor: 'var(--color-accent)' }}
        />
      </label>

      {wm.error && (
        <div role="alert" className="text-xs rounded p-2" style={{ color: 'var(--color-error, #ef4444)', backgroundColor: 'var(--color-error-bg, rgba(239,68,68,0.1))' }}>
          {wm.error}
        </div>
      )}
    </div>
  )
}
