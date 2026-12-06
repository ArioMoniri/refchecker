import { useState } from 'react'
import { useAiDetectionStore } from '../../stores/useAiDetectionStore'

/**
 * Find a detector on Hugging Face and add it by repo id.
 *
 * Search results are candidates exactly as the Hub reports them: a match is
 * not an endorsement and many text classifiers are not AI-text detectors. A
 * model is validated by the backend before it is added (it must load without
 * running code from its repo, and its "AI" output class must be known), and
 * it starts out uncalibrated.
 */
export default function DetectorFinder() {
  const hubResults = useAiDetectionStore((s) => s.hubResults)
  const hubBusy = useAiDetectionStore((s) => s.hubBusy)
  const hubError = useAiDetectionStore((s) => s.hubError)
  const addBusy = useAiDetectionStore((s) => s.addBusy)
  const addError = useAiDetectionStore((s) => s.addError)
  const searchHub = useAiDetectionStore((s) => s.searchHub)
  const addDetectorById = useAiDetectionStore((s) => s.addDetectorById)
  const detectors = useAiDetectionStore((s) => s.detectors)

  const [query, setQuery] = useState('')
  const [spec, setSpec] = useState('')
  const [aiIndex, setAiIndex] = useState('')
  const [added, setAdded] = useState(null)

  const known = new Set((detectors || []).map((d) => d.key))
  const accent = 'var(--color-accent, #3b82f6)'
  const inputStyle = {
    borderColor: 'var(--color-border)',
    backgroundColor: 'var(--color-bg-secondary)',
    color: 'var(--color-text-primary)',
  }

  const add = async (value) => {
    setAdded(null)
    const idx = aiIndex === '' ? null : Number(aiIndex)
    const key = await addDetectorById(value, { aiIndex: Number.isInteger(idx) ? idx : null })
    if (key) {
      setAdded(key)
      setSpec('')
      setAiIndex('')
    }
  }

  return (
    <div className="rounded-lg p-3 border space-y-3" style={{ borderColor: 'var(--color-border)' }}>
      <div>
        <div className="font-medium" style={{ color: 'var(--color-text-primary)' }}>Add a detector from Hugging Face</div>
        <div className="text-xs mt-0.5" style={{ color: 'var(--color-text-muted, #94a3b8)' }}>
          Any sequence-classification model can be added by its repo id. Added models are not
          reviewed by RefChecker, never run code from their repo, and are uncalibrated until you
          calibrate them. Gated models need the <code>HF_TOKEN</code> environment variable.
        </div>
      </div>

      <form
        className="flex gap-2 flex-wrap"
        onSubmit={(e) => { e.preventDefault(); searchHub(query) }}
      >
        <input
          type="search"
          value={query}
          aria-label="Search Hugging Face for detectors"
          placeholder="Search Hugging Face, e.g. ai text detector"
          onChange={(e) => setQuery(e.target.value)}
          className="flex-1 min-w-0 px-2 py-1.5 rounded border text-sm"
          style={inputStyle}
        />
        <button
          type="submit"
          disabled={hubBusy || !query.trim()}
          className="px-3 py-1.5 rounded-lg text-sm font-medium border"
          style={{ borderColor: 'var(--color-border)', color: 'var(--color-text-secondary)', opacity: (hubBusy || !query.trim()) ? 0.5 : 1 }}
        >
          {hubBusy ? 'Searching…' : 'Search'}
        </button>
      </form>
      {hubError && (
        <div className="text-xs rounded p-1.5" role="alert"
          style={{ color: 'var(--color-error, #ef4444)', backgroundColor: 'var(--color-error-bg, rgba(239,68,68,0.1))' }}>{hubError}</div>
      )}
      {Array.isArray(hubResults) && hubResults.length === 0 && !hubBusy && (
        <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>No text-classification models matched.</div>
      )}
      {Array.isArray(hubResults) && hubResults.length > 0 && (
        <ul className="space-y-1.5" data-testid="hub-results">
          {hubResults.map((r) => (
            <li key={r.repo} className="flex items-center justify-between gap-2 text-xs rounded p-1.5 border"
              style={{ borderColor: 'var(--color-border)' }}>
              <div className="min-w-0">
                <div className="font-medium truncate" style={{ color: 'var(--color-text-primary)' }}>{r.repo}</div>
                <div style={{ color: 'var(--color-text-muted, #94a3b8)' }}>
                  {[
                    r.downloads != null ? `${r.downloads} downloads` : null,
                    r.license,
                    r.gated ? 'gated' : null,
                    r.last_modified ? `updated ${String(r.last_modified).slice(0, 10)}` : null,
                  ].filter(Boolean).join(' · ')}
                </div>
              </div>
              {known.has(r.key) ? (
                <span style={{ color: 'var(--color-text-secondary)' }}>Added</span>
              ) : (
                <button
                  type="button"
                  disabled={addBusy}
                  onClick={() => add(r.key)}
                  className="px-2 py-1 rounded text-xs font-medium flex-shrink-0"
                  style={{ backgroundColor: accent, color: 'white', opacity: addBusy ? 0.5 : 1 }}
                >
                  Add
                </button>
              )}
            </li>
          ))}
        </ul>
      )}

      <form
        className="flex gap-2 flex-wrap items-center"
        onSubmit={(e) => { e.preventDefault(); add(spec) }}
      >
        <input
          type="text"
          value={spec}
          aria-label="Hugging Face model id"
          placeholder="hf:owner/model or owner/model@revision"
          onChange={(e) => setSpec(e.target.value)}
          className="flex-1 min-w-0 px-2 py-1.5 rounded border text-sm"
          style={inputStyle}
        />
        <input
          type="number"
          min="0"
          value={aiIndex}
          aria-label="Index of the AI class"
          title="Which output class means AI-generated. Only needed when the model's labels do not say; check its model card."
          placeholder="AI class #"
          onChange={(e) => setAiIndex(e.target.value)}
          className="w-24 px-2 py-1.5 rounded border text-sm"
          style={inputStyle}
        />
        <button
          type="submit"
          disabled={addBusy || !spec.trim()}
          className="px-3 py-1.5 rounded-lg text-sm font-medium"
          style={{ backgroundColor: accent, color: 'white', opacity: (addBusy || !spec.trim()) ? 0.5 : 1 }}
        >
          {addBusy ? 'Checking…' : 'Add by id'}
        </button>
      </form>
      {addError && (
        <div className="text-xs rounded p-1.5 whitespace-pre-wrap" role="alert"
          style={{ color: 'var(--color-error, #ef4444)', backgroundColor: 'var(--color-error-bg, rgba(239,68,68,0.1))' }}>{addError}</div>
      )}
      {added && !addError && (
        <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          Added {added}. Its download has started — see the list above.
        </div>
      )}
    </div>
  )
}
