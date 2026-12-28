import { useCallback, useEffect, useState } from 'react'
import { useConfigStore } from '../../stores/useConfigStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { useAuthStore } from '../../stores/useAuthStore'
import { useKeyStore } from '../../stores/useKeyStore'
import { useAiDetectionStore } from '../../stores/useAiDetectionStore'
import { openExternal, isTauri } from '../../utils/tauriBridge'
import * as api from '../../utils/api'
import Icon from '../common/Icon'

/**
 * First-launch guidance for the app.
 *
 * Shown above the input section when:
 *  - the user hasn't dismissed it in this browser, AND
 *  - they're missing an LLM config, or in single-user/local mode have no
 *    local database directory configured.
 *
 * Dismissed state persists per-browser via localStorage.
 */
const DISMISS_KEY = 'refchecker.onboarding.dismissed.v1'
const API_KEYS_CHANGED_EVENT = 'refchecker:api-keys-updated'

export default function OnboardingBanner({ onOpenSettings }) {
  const configs = useConfigStore(s => s.configs)
  const settings = useSettingsStore(s => s.settings)
  const multiuser = useAuthStore(s => s.multiuser)
  const browserKeys = useKeyStore(s => s.keys)
  const hasLocalKey = useKeyStore(s => s.hasKey)
  const aiDetectionEnabled = useAiDetectionStore(s => s.enabled)
  const aiDetectionBackend = useAiDetectionStore(s => s.backend)
  const [semanticScholarHasKey, setSemanticScholarHasKey] = useState(false)
  const [paperclipHasKey, setPaperclipHasKey] = useState(false)
  const [dismissed, setDismissed] = useState(() => {
    try { return localStorage.getItem(DISMISS_KEY) === '1' } catch { return false }
  })

  // Refetch settings the first time we render so the offline-DB hint
  // doesn't show during the initial paint when settings are still null.
  const fetchSettings = useSettingsStore(s => s.fetchSettings)
  useEffect(() => { fetchSettings?.() }, [fetchSettings])

  const refreshBonusKeyStatuses = useCallback(() => {
    let cancelled = false
    api.getSemanticScholarKeyStatus()
      .then(res => { if (!cancelled) setSemanticScholarHasKey(!!res.data?.has_key) })
      .catch(() => { if (!cancelled) setSemanticScholarHasKey(false) })
    api.getPaperclipKeyStatus()
      .then(res => { if (!cancelled) setPaperclipHasKey(!!res.data?.has_key) })
      .catch(() => { if (!cancelled) setPaperclipHasKey(false) })
    return () => { cancelled = true }
  }, [])

  useEffect(() => {
    const cancelRefresh = refreshBonusKeyStatuses()
    const handleApiKeysChanged = () => { refreshBonusKeyStatuses() }
    window.addEventListener(API_KEYS_CHANGED_EVENT, handleApiKeysChanged)
    return () => {
      cancelRefresh?.()
      window.removeEventListener(API_KEYS_CHANGED_EVENT, handleApiKeysChanged)
    }
  }, [refreshBonusKeyStatuses])

  if (dismissed) return null

  const hasLlm = Array.isArray(configs) && configs.some(c => c.has_key || c.id)
  const dbPathSet = !!settings?.db_path?.value
  const hasBrowserKey = (key) => Boolean(browserKeys?.[key]) || Boolean(hasLocalKey?.(key))
  const hasSemanticScholarKey = hasBrowserKey('semantic_scholar') || semanticScholarHasKey
  const hasPaperclipKey = hasBrowserKey('paperclip') || paperclipHasKey
  const hasAiDetection = !!aiDetectionEnabled
  // Previously auto-hid the banner when LLM and DB were both
  // configured, but that also hid the OPTIONAL bonus steps (Semantic
  // Scholar key, Paperclip key) before the user ever saw them. Users
  // reported "the guide on first page isn't shown" once their
  // primary setup was done. Keep the banner visible until the user
  // explicitly clicks Dismiss; the steps themselves render a green
  // "configured" tag next to their checklist items so the banner
  // doesn't nag for things already done.
  // const allDone = hasLlm && (multiuser || dbPathSet)
  // if (allDone) return null
  void hasLlm; void dbPathSet

  const dismiss = () => {
    try { localStorage.setItem(DISMISS_KEY, '1') } catch { /* storage may be blocked (private mode); dismissal is best-effort */ }
    setDismissed(true)
  }

  const link = (section, text) => (
    <button type="button" onClick={() => onOpenSettings?.(section)} className="rc-text-btn" style={{ fontSize: 'inherit' }}>{text}</button>
  )
  const site = (url, text) => (
    <button type="button" onClick={() => openExternal(url)} className="rc-text-btn" style={{ fontSize: 'inherit' }}>{text}</button>
  )

  const steps = [
    {
      id: 'llm',
      title: 'Add an LLM API key',
      done: hasLlm,
      section: 'LLM',
      why: (
        <>
          Needed for accurate bibliography parsing and for the hallucination check.
          {multiuser
            ? ' OpenAI, Anthropic, Google, or Azure are supported.'
            : ' OpenAI, Anthropic, Google, Azure, or a local vLLM server are supported.'}
          {' '}Paste your key, choose Test connection first, then Save.
        </>
      ),
    },
    !multiuser && {
      id: 'db',
      title: '(Optional) Download the offline database pack',
      done: dbPathSet,
      doneText: 'directory configured',
      section: 'General',
      why: (
        <>
          Verifies against copies of Semantic Scholar, DBLP and OpenAlex on this computer, so most lookups need no
          network round trip. In {link('General', 'Settings, General')}, choose Use default next to Local Database
          Directory, then Build local databases below it.
        </>
      ),
    },
    {
      id: 's2',
      title: 'Bonus: Semantic Scholar API key',
      done: hasSemanticScholarKey,
      section: 'API Keys',
      why: (
        <>
          Lookups with a key have their own rate limit, so checks wait less. The key is free
          at {site('https://www.semanticscholar.org/product/api', 'semanticscholar.org/product/api')}.
        </>
      ),
    },
    {
      id: 'paperclip',
      title: 'Bonus: Paperclip key (biomedical / arXiv full-text)',
      done: hasPaperclipKey,
      section: 'API Keys',
      why: (
        <>
          Adds a second verification source over PMC, bioRxiv, medRxiv, and arXiv full text, for medical and
          life-sciences references the main sources miss. Get a key
          at {site('https://paperclip.gxl.ai/keys', 'paperclip.gxl.ai/keys')}. The next check picks it up.
        </>
      ),
    },
    {
      id: 'ai',
      title: 'Bonus: AI-generated-text detection',
      done: hasAiDetection,
      doneText: 'enabled',
      section: 'AI Detection',
      why: (
        <>
          Optionally flags whether each checked article&apos;s prose looks AI-generated, with a low, medium or high
          likelihood band.
          {aiDetectionBackend === 'llm-judge' && ' LLM judge mode uses the same provider and model selected for hallucination checks.'}
          {' '}Detection is unreliable on technical and non-native-English academic writing. Treat a result as an
          advisory self-check, never as proof.
        </>
      ),
    },
  ].filter(Boolean)

  return (
    <section className="rc-card p-5" aria-labelledby="setup-heading">
      <div className="flex items-start gap-3">
        <div className="flex-1 min-w-0">
          <h2 id="setup-heading" className="rc-section-title">Welcome to RefChecker</h2>
          <p className="rc-hint mt-1" style={{ fontSize: 13, lineHeight: '20px' }}>
            {multiuser
              ? 'You can check a paper right now with public sources. An LLM API key adds better bibliography parsing and the hallucination check.'
              : 'You can check a paper right now with public sources. These optional steps add more.'}
          </p>
        </div>
        <button type="button" onClick={dismiss} className="rc-btn rc-btn-ghost rc-control" title="Hide this banner (re-show by clearing site data)">
          Dismiss
        </button>
      </div>

      <ol className="mt-3">
        {steps.map((step) => (
          <li key={step.id} className="rc-setup-step">
            <span className="rc-setup-mark" aria-hidden="true">{step.done && <Icon name="check" size={14} />}</span>
            <details className="flex-1 min-w-0">
              <summary>
                <span>{step.title}</span>
                {step.done && <span style={{ color: 'var(--color-text-secondary)' }}>— {step.doneText || 'configured'}</span>}
              </summary>
              <p className="rc-hint mt-1 mb-1" style={{ fontSize: 13, lineHeight: '20px' }}>{step.why}</p>
            </details>
            <button
              type="button"
              onClick={() => onOpenSettings?.(step.section)}
              className="rc-btn rc-btn-outline rc-control"
              aria-label={`${step.done ? 'Review' : 'Set up'}: ${step.title}`}
            >
              {step.done ? 'Review' : 'Set up'}
            </button>
          </li>
        ))}
      </ol>
      {isTauri() && (
        <p className="rc-hint mt-3">
          Keys are kept in the encrypted local database, never on a server. Updates are checked on every launch (Settings, App updates).
        </p>
      )}
    </section>
  )
}
