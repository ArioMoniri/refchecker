import { useEffect, useState } from 'react'
import CannotCheckList from '../common/CannotCheckList'
import { useKeyStore } from '../../stores/useKeyStore'
import { OPENAI_PROVENANCE_KEY, useWatermarkStore } from '../../stores/useWatermarkStore'

const muted = { color: 'var(--color-text-secondary)' }
const primary = { color: 'var(--color-text-primary)' }
const border = { borderColor: 'var(--color-border)' }

const PROFILE_PLACEHOLDER = `{
  "name": "my-lab-model",
  "tokenizer": "org/model-id",
  "keys": [654, 400, 836, ...],
  "ngram_len": 5
}`

function Toggle({ label, checked, onChange, children }) {
  return (
    <label className="flex items-start justify-between gap-3">
      <span>
        <span className="text-sm font-medium" style={primary}>{label}</span>
        <span className="block text-xs" style={muted}>{children}</span>
      </span>
      <input
        type="checkbox"
        aria-label={label}
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
        style={{ width: 18, height: 18, flex: 'none', accentColor: 'var(--color-accent)' }}
      />
    </label>
  )
}

function OpenAIKey() {
  const [draft, setDraft] = useState('')
  const { setKey, deleteKey, hasKey } = useKeyStore()
  const saved = hasKey(OPENAI_PROVENANCE_KEY)
  const save = () => { setKey(OPENAI_PROVENANCE_KEY, draft.trim()); setDraft('') }
  return (
    <div className="mt-2">
      <div className="flex gap-2">
        <input
          type="password"
          aria-label="OpenAI API key for the picture check"
          value={draft}
          placeholder={saved ? '•••••••• (saved)' : 'OpenAI API key'}
          onChange={(e) => setDraft(e.target.value)}
          className="rc-input flex-1"
        />
        <button type="button" className="rc-btn rc-btn-form rc-btn-secondary rc-control" disabled={!draft.trim()} onClick={save}>
          Save key
        </button>
        {saved && (
          <button type="button" className="rc-btn rc-btn-form rc-btn-outline rc-control" onClick={() => deleteKey(OPENAI_PROVENANCE_KEY)}>
            Clear
          </button>
        )}
      </div>
      {!saved && <p className="text-xs mt-1" style={{ color: 'var(--color-warning)' }}>This check does not run until a key is saved.</p>}
    </div>
  )
}

/**
 * Settings block for the opt-in checks of AI marks and leftover chatbot text.
 * Everything offered here can run; what cannot be checked is explained in words.
 */
export default function WatermarkSettings({ canManage = true }) {
  const wm = useWatermarkStore()
  const [adding, setAdding] = useState(false)
  const [draft, setDraft] = useState('')

  useEffect(() => { wm.fetchProviders() }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async () => {
    if (await wm.saveProfile(draft)) {
      setDraft('')
      setAdding(false)
    }
  }

  return (
    <div className="pt-3 mt-1 border-t space-y-3" style={border} data-testid="watermark-settings">
      <div>
        <div className="font-medium" style={primary}>AI marks &amp; chatbot traces</div>
        <p className="text-sm mt-1" style={muted}>
          These checks look for things AI tools leave behind. They do not guess from writing style.
          Finding something means a tool was probably used at that spot, which can be allowed.
          Finding nothing never means a text was written by a person.
        </p>
      </div>

      <Toggle label="Find leftover chatbot text" checked={wm.chatbotTraces} onChange={wm.setChatbotTraces}>
        Quotes citation codes such as “oaicite”, links with “utm_source=chatgpt.com”, and sentences
        such as “As an AI language model, I …”, with their page. Runs on this computer or server.
        Always on together with “Detect AI-generated text”.
      </Toggle>

      <Toggle label="Check the PDF’s origin notes" checked={wm.provenanceMetadata} onChange={wm.setProvenanceMetadata}>
        Validates signed Content Credentials (C2PA) in the PDF and its JPEG pictures and names the
        signer, for example OpenAI, Adobe or Claude. Also shows which program made the PDF. Both are
        easily removed, so this is context, not evidence.
        {wm.c2paLibrary === false && (
          <span className="block mt-1" style={{ color: 'var(--color-warning)' }}>
            Signatures cannot be validated here yet: run “pip install c2pa-python” on the server.
          </span>
        )}
      </Toggle>

      <div>
        <Toggle label="Ask OpenAI about the pictures" checked={wm.openaiProvenance} onChange={wm.setOpenaiProvenance}>
          By switching this on you agree that <strong>the pictures in the PDF, which may be
          unpublished, are sent to OpenAI</strong>. The text is never sent. OpenAI answers whether a
          picture carries its own marks, up to 20 pictures a check. Needs your OpenAI API key.
        </Toggle>
        {wm.openaiProvenance && <OpenAIKey />}
      </div>

      <CannotCheckList rows={wm.cannotCheck} />

      {/* Keyed SynthID-Text profile */}
      <div>
        <label className="block text-sm font-medium mb-1" style={primary} htmlFor="wm-profile">
          SynthID-Text key profile
        </label>
        <p className="text-xs mb-1" style={muted}>
          For groups that run their own model: tests the text for a SynthID-Text watermark made with
          your keys. Leave this off if you do not have such keys.
        </p>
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
                style={{ ...border, color: 'var(--color-error)' }}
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
              className="rc-btn rc-btn-primary rc-control mt-1"
              disabled={wm.busy || !draft.trim()}
              onClick={submit}
            >
              {wm.busy ? 'Saving…' : 'Save profile'}
            </button>
          </div>
        )}
      </div>

      {wm.error && (
        <div role="alert" className="text-xs rounded p-2" style={{ color: 'var(--color-error)', backgroundColor: 'var(--color-error-bg)' }}>
          {wm.error}
        </div>
      )}
    </div>
  )
}
