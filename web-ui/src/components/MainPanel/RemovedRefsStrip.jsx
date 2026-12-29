import { useState } from 'react'
import Icon from '../common/Icon'

const SHOWN = 6

/**
 * The references removed from this check in this session, each with an Undo.
 * Shared by the References and Corrections tabs.
 */
export default function RemovedRefsStrip({ removedRefs, busy, onRestore, onClear }) {
  const [all, setAll] = useState(false)
  if (!removedRefs?.length) return null
  const shown = all ? removedRefs : removedRefs.slice(0, SHOWN)
  return (
    <div
      className="px-4 py-2 border-t text-xs flex items-center gap-2 flex-wrap"
      style={{ borderColor: 'var(--color-border)', background: 'var(--color-bg-tertiary)', color: 'var(--color-text-secondary)' }}
    >
      <span style={{ fontWeight: 500 }}>Removed ({removedRefs.length})</span>
      <span>Choose one to put it back and verify it again.</span>
      <div className="flex flex-wrap gap-1.5 ml-auto">
        {shown.map((snap) => {
          const name = String(snap.title || snap.doi || snap.arxiv_id || 'Reference without a title')
          return (
            <button
              key={snap._stashKey}
              type="button"
              onClick={() => onRestore(snap)}
              disabled={busy}
              className="rc-btn rc-btn-sm rc-btn-outline rc-control"
              title={`Undo remove: ${name}`}
            >
              <Icon name="undo" size={12} /> {name.length > 48 ? `${name.slice(0, 48)}…` : name}
            </button>
          )
        })}
        {removedRefs.length > SHOWN && (
          <button type="button" onClick={() => setAll((v) => !v)} aria-expanded={all} className="rc-btn rc-btn-sm rc-btn-ghost rc-control">
            {all ? 'Show fewer' : `Show ${removedRefs.length - SHOWN} more`}
          </button>
        )}
        <button type="button" onClick={onClear} className="rc-btn rc-btn-sm rc-btn-ghost rc-control" title="Forget the removed references. They cannot be put back after this.">
          Clear
        </button>
      </div>
    </div>
  )
}
