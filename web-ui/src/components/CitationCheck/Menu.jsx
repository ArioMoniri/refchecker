import { useEffect, useRef, useState } from 'react'
import GlassSurface from '../common/GlassSurface'

/** A button with a panel below it. Escape and a click outside close only the panel. */
export default function Menu({ label, children, align = 'right', buttonRef, disabled = false }) {
  const [open, setOpen] = useState(false)
  const root = useRef(null)
  const ownButton = useRef(null)
  const button = buttonRef || ownButton

  useEffect(() => {
    if (!open) return undefined
    const outside = (event) => { if (!root.current?.contains(event.target)) setOpen(false) }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])

  return (
    <div
      className="cc-menu"
      ref={root}
      onKeyDown={(event) => {
        if (event.key === 'Escape' && open) {
          event.stopPropagation()
          setOpen(false)
          button.current?.focus()
        }
      }}
    >
      <button ref={button} type="button" className="cc-button" aria-expanded={open} disabled={disabled} onClick={() => setOpen((value) => !value)}>
        {label}
        <svg className="cc-chevron" width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" aria-hidden="true"><path d="m5 9 7 7 7-7" /></svg>
      </button>
      {open && (
        <div className={`cc-menu-panel ${align === 'left' ? 'cc-menu-left' : ''}`}>
          <GlassSurface kind="menu" />
          <div className="cc-menu-body">
            {typeof children === 'function' ? children(() => { setOpen(false); button.current?.focus() }) : children}
          </div>
        </div>
      )}
    </div>
  )
}
