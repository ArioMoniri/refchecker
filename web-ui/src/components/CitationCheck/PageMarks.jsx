import VerdictIcon from './VerdictIcon'
import { SHORT_LABELS, placeBadges } from './citationCheck'

/**
 * Marks of the cited sentences on one PDF page. The places come from the text
 * reader in the core, so a mark covers exactly the sentence that was checked.
 * The badge is the button; the rectangles repeat it for the mouse.
 */
export default function PageMarks({ marks, selectedId, onSelect, pageNumber, width, height }) {
  const here = marks.filter((mark) => mark.rects.some((rect) => rect.page === pageNumber))
  if (!here.length) return null
  const badges = placeBadges(here.filter((mark) => mark.page === pageNumber), height)
  return (
    <div className="cc-page">
      {here.flatMap((mark) => mark.rects.filter((rect) => rect.page === pageNumber).map((rect, index) => (
        <div
          key={`${mark.id}-${index}`}
          className="cc-rect"
          data-verdict={mark.lead}
          data-selected={mark.id === selectedId || undefined}
          data-dimmed={mark.dimmed || undefined}
          onClick={() => onSelect(mark)}
          style={{
            left: rect.x0 * width, top: rect.y0 * height,
            width: (rect.x1 - rect.x0) * width, height: (rect.y1 - rect.y0) * height,
          }}
        />
      )))}
      {badges.map(({ mark, side, top }) => (
        <button
          key={mark.id}
          type="button"
          className="cc-badge"
          data-mark={mark.id}
          data-selected={mark.id === selectedId || undefined}
          data-dimmed={mark.dimmed || undefined}
          aria-label={mark.name}
          title={mark.verdicts.map((verdict) => `${mark.counts[verdict]} ${SHORT_LABELS[verdict].toLowerCase()}`).join(', ')}
          tabIndex={mark.id === selectedId ? 0 : -1}
          onClick={() => onSelect(mark)}
          style={{ top, [side]: 6 }}
        >
          {mark.verdicts.map((verdict) => (
            <span key={verdict} style={{ display: 'inline-flex', alignItems: 'center' }}>
              <VerdictIcon verdict={verdict} size={16} />
              {mark.counts[verdict] > 1 && <span aria-hidden="true">{mark.counts[verdict]}</span>}
            </span>
          ))}
        </button>
      ))}
    </div>
  )
}
