import { useEffect, useRef } from 'react'
import VerdictIcon from './VerdictIcon'
import { SHORT_LABELS, groupBySentence, isReviewed, scrollBehavior, verdictOf } from './citationCheck'

const optionId = (claimId) => `cc-claim-${claimId}`

/** The review queue. One tab stop; the active row follows the selection. */
export default function ClaimList({ claims, sentences, references, reviews, bases, selectedId, onSelect, onOpen, listRef, scrollToSelection }) {
  const own = useRef(null)
  const list = listRef || own
  const byRef = new Map(references.map((row) => [row.ref_id, row]))

  useEffect(() => {
    if (!selectedId || !scrollToSelection) return
    list.current?.querySelector(`#${optionId(selectedId)}`)?.scrollIntoView?.({ block: 'nearest', behavior: scrollBehavior() })
  }, [selectedId, scrollToSelection, list])

  return (
    <div
      ref={list}
      className="cc-list"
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
            const source = claim.source?.kind ? bases[claim.source.kind] : null
            const details = [
              `Reference ${claim.ref_number}${author ? `, ${author}` : ''}${reference?.year ? ` ${reference.year}` : ''}`,
              source,
              isReviewed(reviews, claim.id) ? 'Reviewed' : null,
              claim.flags.includes('number_not_in_quote') ? 'Number not in the quote' : null,
              claim.group_size > 1 ? `Cited with ${claim.group_size - 1} ${claim.group_size === 2 ? 'other' : 'others'}` : null,
            ].filter(Boolean)
            return (
              <div
                key={claim.id}
                id={optionId(claim.id)}
                role="option"
                aria-selected={claim.id === selectedId}
                aria-label={`${SHORT_LABELS[verdict]}. ${claim.text}. ${details.join('. ')}.`}
                className="cc-row"
                onClick={() => { onSelect(claim.id); onOpen() }}
              >
                <span style={{ paddingTop: 1 }}><VerdictIcon verdict={verdict} /></span>
                <span>
                  <strong style={{ fontWeight: 600, fontSize: 13 }}>{SHORT_LABELS[verdict]}</strong>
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
