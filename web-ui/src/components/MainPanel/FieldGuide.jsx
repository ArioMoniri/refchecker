import { useState } from 'react'
import Icon from '../common/Icon'
import SegmentedControl from '../common/SegmentedControl'

/**
 * Field-specific guidance shown on the input screen. Static, factual guidance
 * about which identifiers/sources matter per discipline and how RefChecker
 * treats them — NOT generated or example data. Dismissible per-browser.
 */
const DISMISS_KEY = 'refchecker.fieldguide.dismissed.v1'

const FIELDS = [
  {
    id: 'ml', label: 'ML / CS', tips: [
      'Many citations are arXiv preprints — paste an arXiv ID/URL or upload the PDF; arXiv, DBLP and Semantic Scholar are queried.',
      'Conference papers (NeurIPS, ICML, ACL) often have no DOI; title + venue + year matching carries the verification.',
      'Preprint-vs-published drift shows as a minor year/venue note, not an error.',
    ],
  },
  {
    id: 'medicine', label: 'Medicine / Biology', tips: [
      'Cited works usually have a PMID and/or DOI — PubMed, Crossref and OpenAlex are cross-checked.',
      'NLM journal abbreviations and "et al." truncation are common; these are downweighted as minor warnings.',
      'Run "Check for retractions" after a check — clinical citations are where a retracted source matters most.',
    ],
  },
  {
    id: 'physics', label: 'Physics / Astro', tips: [
      'arXiv identifiers verify directly; large-collaboration author lists are matched leniently.',
      'A single-name "et al." against a hundred-author paper will not be flagged.',
    ],
  },
  {
    id: 'social', label: 'Social science / Humanities', tips: [
      'Books, chapters and reports may have no DOI; title + author + year + publisher matching is used, and "unverified" does not mean "wrong".',
      'Page/edition specifics are not auto-verified — review those manually.',
    ],
  },
]

export default function FieldGuide() {
  const [dismissed, setDismissed] = useState(() => {
    try { return localStorage.getItem(DISMISS_KEY) === '1' } catch { return false }
  })
  const [active, setActive] = useState('ml')
  const [open, setOpen] = useState(false)
  if (dismissed) return null
  const field = FIELDS.find((f) => f.id === active) || FIELDS[0]
  const dismiss = () => { try { localStorage.setItem(DISMISS_KEY, '1') } catch { /* ignore */ } setDismissed(true) }

  return (
    <section className="rc-card px-5 py-3" aria-label="Field guide">
      <div className="flex items-center gap-2">
        <button type="button" className="rc-disclosure" aria-expanded={open} onClick={() => setOpen(v => !v)}>
          <Icon name={open ? 'chevron-down' : 'chevron-right'} />
          <span>Field guide</span>
          <span className="rc-hint">{open ? 'Which identifiers and sources matter in your field' : `What to expect in ${field.label}`}</span>
        </button>
        <button type="button" onClick={dismiss} className="rc-btn rc-btn-ghost rc-control ml-auto" title="Dismiss">Dismiss</button>
      </div>
      {open && (
        <div className="pt-2 pb-1">
          <div className="max-w-full overflow-x-auto">
            <SegmentedControl
              size="sm"
              aria-label="Field"
              value={active}
              onValueChange={setActive}
              items={FIELDS.map((f) => ({ value: f.id, label: f.label }))}
            />
          </div>
          <ul className="mt-3 pl-4 space-y-1 text-[13px]" style={{ listStyleType: 'disc', color: 'var(--color-text-secondary)' }}>
            {field.tips.map((t) => <li key={t}>{t}</li>)}
          </ul>
        </div>
      )}
    </section>
  )
}
