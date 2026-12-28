const TITLE_LABELS = {
  title_repaired_from_doi: { original_title: 'First read as:' },
  matched_by_locator: { matched_title: 'Record title:' },
}

/** A label in a fixed column with text beside it, linked when a URL is given. */
export function LabelledRow({ label, url, onOpen, children }) {
  if (!children) return null
  return (
    <div className="flex gap-2 mt-0.5" style={{ minWidth: 0 }}>
      <span className="flex-shrink-0 whitespace-nowrap" style={{ minWidth: '120px', color: 'var(--color-text-secondary)' }}>{label}</span>
      <div dir="auto" style={{ minWidth: 0, overflowWrap: 'anywhere' }}>
        {url ? (
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={onOpen?.(url)}
            className="hover:underline"
            style={{ color: 'var(--color-link)' }}
          >
            {children}
            <span className="sr-only"> (opens in a new tab)</span>
          </a>
        ) : children}
      </div>
    </div>
  )
}

/** How a reference was read or matched: remarks from the core, not issues. */
export default function ReferenceNotes({ notes, CollapsibleText }) {
  if (!Array.isArray(notes) || notes.length === 0) return null
  return notes.map((note) => {
    const titles = Object.entries(TITLE_LABELS[note.code] || {}).filter(([key]) => note[key])
    return (
      <div key={note.code} className="flex items-start gap-2 mt-2" style={{ color: 'var(--color-text-secondary)', wordBreak: 'break-word' }}>
        <svg className="w-4 h-4 mt-0.5 flex-shrink-0" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
          <circle cx="12" cy="12" r="10" />
          <path d="M12 11v5" strokeLinecap="round" />
          <circle cx="12" cy="8" r="0.6" fill="currentColor" />
        </svg>
        <div className="min-w-0 flex-1">
          <div>{note.text}</div>
          {titles.map(([key, label]) => (
            <LabelledRow key={key} label={label}><CollapsibleText text={note[key]} /></LabelledRow>
          ))}
        </div>
      </div>
    )
  })
}
