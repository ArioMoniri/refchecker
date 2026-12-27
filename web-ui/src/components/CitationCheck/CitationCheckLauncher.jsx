import { useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import CitationCheckWorkspace from './CitationCheckWorkspace'
import { countsLine } from './citationCheck'
import { useCitationCheck } from './useCitationCheck'
import './citationCheck.css'

/** The summary row in the results, and the button that opens the workspace. Opening never starts a run. */
export default function CitationCheckLauncher({ checkId, paperTitle, onOpenCorrections }) {
  const state = useCitationCheck(checkId)
  const [open, setOpen] = useState(false)
  const button = useRef(null)
  if (!checkId || checkId <= 0) return null
  const { data } = state
  const hasClaims = Boolean(data?.run?.counts?.claims)

  const close = () => {
    setOpen(false)
    button.current?.focus()
  }

  return (
    <section className="cc-launcher" aria-label="Citation check">
      <div className="cc-grow" style={{ flexBasis: 280 }}>
        <h2 style={{ margin: 0, fontSize: 14, fontWeight: 600, color: 'var(--color-text-primary)' }}>Citation check</h2>
        <p className="cc-secondary" style={{ margin: 0, fontSize: 13 }}>
          {hasClaims ? countsLine(data.run) : 'Check whether each cited work exists and supports the sentence that cites it.'}
        </p>
      </div>
      <button ref={button} type="button" className="cc-button" onClick={() => setOpen(true)}>
        {data?.active ? 'View progress' : 'Open citation check'}
      </button>
      {open && createPortal(
        <CitationCheckWorkspace
          checkId={checkId}
          paperTitle={paperTitle}
          state={state}
          onClose={close}
          onOpenCorrections={() => { setOpen(false); onOpenCorrections?.() }}
        />,
        document.body,
      )}
    </section>
  )
}
