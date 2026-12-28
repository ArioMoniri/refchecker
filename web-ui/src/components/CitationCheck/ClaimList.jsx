import { useEffect, useRef } from 'react'
import VerdictIcon from './VerdictIcon'
import { SHORT_LABELS, changedUploadText, groupBySentence, isReviewed, scrollBehavior, verdictOf } from './citationCheck'

const optionId = (claimId) => `cc-claim-${claimId}`

/** The review queue. One tab stop; the active row follows the selection. */
export default function ClaimList({ claims, sentences, references, reviews, vocabulary, changedUploads, selectedId, onSelect, onOpen, listRef, scrollToSelection, live = false }) {
  const own = useRef(null)
  const list = listRef || own
  const byRef = new Map(references.map((row) => [row.ref_id, row]))

  // Coming back to the list lands on the selected row at once; only a step within the list scrolls.
  const shownBefore = useRef(false)
  useEffect(() => {
    const smooth = shownBefore.current
    shownBefore.current = true
    if (!selectedId || !scrollToSelection) return
    const row = list.current?.querySelector(`#${optionId(selectedId)}`)
    row?.scrollIntoView?.({ block: 'nearest', behavior: smooth ? scrollBehavior(row, list.current.closest('.cc-scroll')) : 'auto' })
  }, [selectedId, scrollToSelection, list])

  return (
    <div
      ref={list}
      className="cc-list cc-fade"
      data-live={live || undefined}
      role="listbox"
      tabIndex={0}
      aria-label="Claims"
      aria-activedescendant={selectedId && claims.some((claim) => claim.id === selectedId) ? optionId(selectedId) : undefined}
    >
      {groupBySentence(claims, sentences).map((group) => (
        <div key={`${group.sentenceId}-${group.claims[0].id}`} role="group" aria-label={group.sentence?.page ? `Page ${group.sentence.page}` : 'Sentence'}>
          <div className="cc-group cc-truncate" aria-hidden="true">
            {group.sentence?.page ? `Page ${group.sentence.page}: ` : ''}&ldquo;{group.sentence?.text}&rdquo;
          </div>
          {group.claims.map((claim) => {
            const reference = byRef.get(claim.ref_id)
            const verdict = verdictOf(claim)
            const author = reference?.authors?.[0]
            const source = claim.source?.kind ? vocabulary.bases[claim.source.kind] : null
            const why = vocabulary.reasons_short?.[claim.reason] || null
            const details = [
              `Reference ${claim.ref_number}${author ? `, ${author}` : ''}${reference?.year ? ` ${reference.year}` : ''}`,
              source,
              changedUploadText(claim, changedUploads),
              isReviewed(reviews, claim.id) ? 'Reviewed' : null,
              ...claim.flags.map((flag) => vocabulary.listed_flags?.[flag]),
              claim.group_size > 1 ? `Cited with ${claim.group_size - 1} ${claim.group_size === 2 ? 'other' : 'others'}` : null,
            ].filter(Boolean)
            return (
              <div
                key={claim.id}
                id={optionId(claim.id)}
                role="option"
                aria-selected={claim.id === selectedId}
                aria-label={`${SHORT_LABELS[verdict]}. ${claim.text}. ${why ? `${why}. ` : ''}${details.join('. ')}.`}
                className="cc-row"
                data-verdict={verdict}
                onClick={() => { onSelect(claim.id); onOpen() }}
              >
                <span style={{ paddingTop: 1 }}><VerdictIcon verdict={verdict} /></span>
                <span>
                  <strong style={{ fontWeight: 600, fontSize: 13 }}>{SHORT_LABELS[verdict]}</strong>
                  {why && <span className="cc-small cc-secondary">{` \u00b7 ${why}`}</span>}
                  <span className="cc-clamp">{claim.text}</span>
                  <span className="cc-small cc-secondary">{details.join(' \u00b7 ')}</span>
                </span>
              </div>
            )
          })}
        </div>
      ))}
    </div>
  )
}
