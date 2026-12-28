import { useEffect, useRef, useState } from 'react'
import FullTextUpload from './FullTextUpload'
import VerdictIcon from './VerdictIcon'
import { SHORT_LABELS, changedUploadText, isReviewed, verdictOf } from './citationCheck'

const safeUrl = (url) => (/^https?:\/\//i.test(url || '') ? url : null)

/** The sentence with its citations emphasised. Plain text throughout. */
function Sentence({ sentence, marker }) {
  const parts = []
  let position = 0
  for (const [index, item] of (sentence.markers || []).entries()) {
    parts.push(sentence.text.slice(position, item.start))
    const text = sentence.text.slice(item.start, item.end)
    parts.push(item.text === marker ? <strong key={index}>{text}</strong> : text)
    position = item.end
  }
  parts.push(sentence.text.slice(position))
  return <p>{parts}</p>
}

/** The last *count* characters, from the start of a word. */
const lastWords = (text, count) => (text.length > count ? text.slice(-count).replace(/^\S*\s/, '') : text)

function Quote({ item, role }) {
  const [more, setMore] = useState(false)
  // The core sends at least one full sentence on each side. In a low window less comes before the quote, so that the quote is in view.
  const [lead] = useState(() => (window.matchMedia?.('(max-height: 850px)')?.matches ? 120 : 300))
  const long = item.context_before.length > lead + 40 || item.context_after.length > 340
  const before = more || !long ? item.context_before : lastWords(item.context_before, lead)
  const after = more || !long ? item.context_after : item.context_after.slice(0, 300).replace(/\s\S*$/, '')
  return (
    <blockquote className="cc-quote">
      {role && <div className="cc-small" style={{ fontWeight: 600 }}>{role}</div>}
      {before && !/^[A-Z0-9"\u201c([]/.test(before) && '\u2026'}{before}<mark>{item.quote}</mark>{after}{after && !/[.!?)"\u201d\]]\s*$/.test(after) && '\u2026'}
      {long && <div><button type="button" className="cc-link" onClick={() => setMore((value) => !value)}>{more ? 'Show less' : 'Show more'}</button></div>}
      {item.section && <div className="cc-small cc-secondary">{`Section: ${item.section}`}</div>}
    </blockquote>
  )
}

export default function EvidenceView({
  claim, sentence, reference, group, vocabulary, reviews, located, upload, changedUploads, canEdit, busy, maxMb, hasModel, claimCount,
  onBack, onUpload, onRemoveUpload, onStored, onShowReference, onSelectClaim, onShowDocument,
}) {
  const heading = useRef(null)
  const verdict = verdictOf(claim)
  const reviewed = isReviewed(reviews, claim.id)
  const outdated = Boolean(reviews[claim.id]) && !reviewed
  const source = claim.source || {}
  const needsText = claim.verdict !== null && (!source.kind || source.kind !== 'full_text')
  const text = vocabulary.verdicts.find((row) => row.key === verdict)
  const url = safeUrl(source.url)

  // Opening the view, or changing the claim from outside the panel, puts the focus on the verdict.
  // Stepping with the Previous and Next buttons leaves it where it is.
  useEffect(() => {
    const focused = document.activeElement
    if (!focused || focused === document.body || !focused.closest('.cc-footer')) heading.current?.focus({ preventScroll: true })
  }, [claim.id])

  // A new check turns off the buttons it was started from. When it ends, the focus goes to the verdict instead of nowhere.
  const wasBusy = useRef(busy)
  useEffect(() => {
    if (wasBusy.current && !busy && (!document.activeElement || document.activeElement === document.body)) heading.current?.focus({ preventScroll: true })
    wasBusy.current = busy
  }, [busy])

  const changed = changedUploadText(claim, changedUploads)
  const pointer = claim.kind === 'pointer'

  return (
    <article aria-label="Claim" className="cc-from-right">
      <div className="cc-section" style={{ display: 'flex', justifyContent: 'space-between', gap: 8, flexWrap: 'wrap', padding: '8px 16px' }}>
        <button type="button" className="cc-link" onClick={onBack}>Back to claims</button>
        {onShowDocument && <button type="button" className="cc-link" onClick={onShowDocument}>Show in document</button>}
      </div>
      <div className="cc-section" style={{ borderTop: 0, paddingTop: 0 }}>
        <h2 ref={heading} tabIndex={-1} className="cc-verdict"><VerdictIcon verdict={verdict} size={22} />{text?.label || SHORT_LABELS[verdict]}</h2>
        <p style={{ marginTop: 4 }}>{claim.verdict === null ? 'This claim has not been checked yet.' : claim.reason_text || text?.text}</p>
        {claim.missing && <p style={{ marginTop: 4 }}>{`Not in the passage, according to the model: ${claim.missing}`}</p>}
        {claim.flags.filter((flag) => flag !== 'grouped_citation' || group.length > 1).map((flag) => (
          <p key={flag} style={{ marginTop: 4 }}><span className="cc-chip">Note</span> {vocabulary.flags[flag] || flag}</p>
        ))}
        {changed && <p style={{ marginTop: 4 }}><span className="cc-chip">Out of date</span> {`${changed}. Check again to update this result.`}</p>}
        {outdated && <p style={{ marginTop: 4 }}>You reviewed an earlier result. It has changed since.</p>}
      </div>
      <div className="cc-section">
        <h3>{pointer ? 'No statement to check' : 'Claim checked'}</h3>
        <p>{claim.text}</p>
        <p className="cc-small cc-secondary" style={{ marginTop: 4 }}>
          {pointer ? 'The sentence only points to this work.' : claim.split === 'model' ? 'Written by the model from the sentence in the paper.' : 'Taken word for word from the sentence in the paper, without the citation.'}
        </p>
      </div>
      {claim.evidence.length > 0 && (
        <div className="cc-section">
          <h3>In the source</h3>
          {claim.evidence.map((item) => <Quote key={`${claim.id}-${item.start}`} item={item} role={claim.evidence.length > 1 || item.role !== 'supports' ? vocabulary.roles?.[item.role] : null} />)}
          <p className="cc-small cc-secondary" style={{ marginTop: 8 }}>The marked words were found word for word in the source text.</p>
        </div>
      )}
      <div className="cc-section">
        <h3>{`In the paper${sentence?.page ? `, page ${sentence.page}` : ''}`}</h3>
        {sentence && <Sentence sentence={sentence} marker={claim.marker} />}
        {!located && <p className="cc-small cc-secondary" style={{ marginTop: 4 }}>Not located in the PDF. The sentence is shown here as it was read.</p>}
      </div>
      {claim.model_note && (
        <div className="cc-section">
          <h3>{'Model\u2019s reason'}</h3>
          <p>{claim.model_note}</p>
        </div>
      )}
      <div className="cc-section">
        <h3>{`Reference ${claim.ref_number}`}</h3>
        <p style={{ overflowWrap: 'anywhere' }}>{reference?.cited_text}</p>
        <p className="cc-small cc-secondary" style={{ marginTop: 4 }}>
          {[
            source.kind ? vocabulary.bases[source.kind] : null,
            source.version ? `version: ${source.version}` : null,
            claim.passages_read !== null && claim.passages_total !== null ? `${claim.passages_read} of ${claim.passages_total} passages read` : null,
            claim.dropped_quotes ? `${claim.dropped_quotes} ${claim.dropped_quotes === 1 ? 'quote' : 'quotes'} discarded` : null,
            claim.judged_at ? `checked ${claim.judged_at.slice(0, 10)}${claim.from_cache ? ', kept from an earlier run' : ''}` : null,
          ].filter(Boolean).join(' \u00b7 ')}
        </p>
        {url && <a className="cc-link" href={url} target="_blank" rel="noreferrer">Open the source</a>}
        {group.length > 1 && (
          <div style={{ marginTop: 8 }}>
            <h3>{`Cited together as ${claim.marker}`}</h3>
            {group.map((other) => (
              <button key={other.id} type="button" className="cc-option" aria-current={other.id === claim.id || undefined} onClick={() => onSelectClaim(other.id)}>
                <VerdictIcon verdict={verdictOf(other)} size={16} />
                <span>{`Reference ${other.ref_number}: ${SHORT_LABELS[verdictOf(other)]}`}{other.id === claim.id ? ' (shown)' : ''}</span>
              </button>
            ))}
          </div>
        )}
      </div>
      <div className="cc-section" style={{ display: 'grid', gap: 10 }}>
        <div className="cc-actions">
          <button type="button" className="cc-button" onClick={onShowReference}>Show the reference</button>
        </div>
        {canEdit && (needsText || upload) && (
          <FullTextUpload
            key={claim.ref_id} refId={claim.ref_id} upload={upload} onUpload={onUpload} onRemove={onRemoveUpload} onStored={onStored}
            disabled={busy} maxMb={maxMb} claimCount={claimCount} hasModel={hasModel}
          />
        )}
      </div>
    </article>
  )
}
