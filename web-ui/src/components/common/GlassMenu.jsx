import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import GlassSurface from './GlassSurface'
import { focusableIn, useEscapeLayer } from './layers'
import { isEventInside } from '../../utils/clickOutside'

const MenuRole = createContext('menu')

const GAP = 6
const EDGE = 8

/**
 * A menu or small popover on glass, opened by a button.
 *
 * It is portalled to <body>, so no card or toolbar can clip it, and placed next
 * to its trigger: below by default, above when there is more room there.
 *
 * @param {(props: object, state: {open: boolean}) => React.ReactNode} trigger
 *   Renders the button. Spread the props on it.
 * @param {'menu'|'dialog'} role
 *   'menu' for a list of MenuItem (arrow keys move); 'dialog' when it holds
 *   form controls (Tab moves).
 * @param {React.ReactNode | ((close: () => void) => React.ReactNode)} children
 */
export default function GlassMenu({
  trigger,
  children,
  label,
  align = 'end',
  role = 'menu',
  width,
  open: controlled,
  onOpenChange,
  className = '',
}) {
  const [own, setOwn] = useState(false)
  const open = controlled ?? own
  const anchor = useRef(null)
  const panel = useRef(null)
  const [place, setPlace] = useState(null)

  const setOpen = useCallback((next) => {
    if (controlled === undefined) setOwn(next)
    onOpenChange?.(next)
  }, [controlled, onOpenChange])

  const triggerButton = () => anchor.current?.querySelector('button, a, [tabindex]')
  const close = useCallback((refocus = true) => {
    setOpen(false)
    if (refocus) triggerButton()?.focus()
  }, [setOpen])

  useEscapeLayer(open, () => close())

  useLayoutEffect(() => {
    if (!open) { setPlace(null); return undefined }
    const compute = () => {
      const from = anchor.current?.getBoundingClientRect()
      const box = panel.current
      if (!from || !box) return
      const vw = document.documentElement.clientWidth || window.innerWidth
      const vh = window.innerHeight
      const below = vh - from.bottom - GAP - EDGE
      const above = from.top - GAP - EDGE
      const up = box.scrollHeight > below && above > below
      const wanted = align === 'start' ? from.left : from.right - box.offsetWidth
      const next = {
        left: Math.max(EDGE, Math.min(wanted, vw - box.offsetWidth - EDGE)),
        maxHeight: Math.max(160, up ? above : below),
        up,
        ...(up ? { bottom: vh - from.top + GAP } : { top: from.bottom + GAP }),
      }
      setPlace((prev) => (prev && ['left', 'top', 'bottom', 'maxHeight'].every((k) => prev[k] === next[k]) ? prev : next))
    }
    compute()
    window.addEventListener('scroll', compute, true)
    window.addEventListener('resize', compute)
    return () => {
      window.removeEventListener('scroll', compute, true)
      window.removeEventListener('resize', compute)
    }
  }, [open, align])

  useEffect(() => {
    if (!open) return undefined
    const onDown = (event) => {
      if (isEventInside(event, anchor.current) || isEventInside(event, panel.current)) return
      setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open, setOpen])

  // Move focus in once the panel is placed; focusing it earlier would scroll
  // the page to where it was first laid out.
  const placed = !!place
  useEffect(() => {
    if (open && placed) focusableIn(panel.current)[0]?.focus({ preventScroll: true })
  }, [open, placed])

  // Closed from outside (an item that starts a download, say): give focus back
  // to the trigger instead of dropping it on <body>.
  useEffect(() => {
    if (!open) return undefined
    return () => { if (document.activeElement === document.body) triggerButton()?.focus({ preventScroll: true }) }
  }, [open])

  const onPanelKeyDown = (event) => {
    const items = focusableIn(panel.current)
    if (event.key === 'Tab') {
      // The panel is at the end of <body>; leaving it by Tab closes it.
      const edge = event.shiftKey ? items[0] : items[items.length - 1]
      if (role === 'menu' || document.activeElement === edge) { event.preventDefault(); close() }
      return
    }
    if (role !== 'menu') return
    const at = items.indexOf(document.activeElement)
    const to = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key]
    if (to === undefined || items.length === 0) return
    event.preventDefault()
    items[(to + items.length) % items.length].focus()
  }

  return (
    <span ref={anchor} className="rc-menu-anchor">
      {trigger({
        'aria-haspopup': role,
        'aria-expanded': open,
        onClick: () => (open ? close(false) : setOpen(true)),
      }, { open })}
      {open && createPortal(
        <div
          ref={panel}
          role={role}
          aria-label={label}
          className={`rc-menu ${className}`.trim()}
          data-align={align}
          data-up={place?.up ? '' : undefined}
          onKeyDown={onPanelKeyDown}
          style={place
            ? { left: place.left, top: place.top, bottom: place.bottom, maxHeight: place.maxHeight, width }
            : { left: 0, top: 0, visibility: 'hidden', width }}
        >
          <GlassSurface kind="menu" />
          <div className="rc-menu-body" role={role === 'menu' ? 'presentation' : undefined}>
            <MenuRole.Provider value={role}>
              {typeof children === 'function' ? children(close) : children}
            </MenuRole.Provider>
          </div>
        </div>,
        document.body,
      )}
    </span>
  )
}

/** A row in a GlassMenu. In a 'dialog' popover it stays a plain button. */
export function MenuItem({ icon, hint, destructive = false, className = '', children, ...props }) {
  const role = useContext(MenuRole)
  return (
    <button
      type="button"
      role={role === 'menu' ? 'menuitem' : undefined}
      className={`rc-menu-item ${destructive ? 'rc-menu-item-destructive' : ''} ${className}`.trim()}
      {...props}
    >
      {icon && <span className="rc-menu-icon">{icon}</span>}
      <span className="rc-menu-text">
        <span>{children}</span>
        {hint && <span className="rc-menu-hint">{hint}</span>}
      </span>
    </button>
  )
}

export function MenuLabel({ children }) {
  return <div className="rc-menu-label" role="presentation">{children}</div>
}

export function MenuSeparator() {
  return <div className="rc-menu-separator" role="separator" />
}
