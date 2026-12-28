import { useEffect, useId, useRef } from 'react'
import { createPortal } from 'react-dom'
import GlassSurface from './GlassSurface'
import Icon from './Icon'
import { useEscapeLayer, useFocusTrap } from './layers'

let openDialogs = 0
function lockScroll() {
  openDialogs += 1
  document.body.style.overflow = 'hidden'
  return () => {
    openDialogs -= 1
    if (openDialogs === 0) document.body.style.overflow = ''
  }
}

/**
 * A panel over the page: solid body, glass title bar and footer that the body
 * scrolls beneath. For a single yes/no question use ConfirmDialog.
 *
 * It is not a native top-layer <dialog>: author cards, comboboxes and menus
 * are portalled to <body> and would open underneath one.
 *
 * @param {'sm'|'md'|'lg'|'xl'|'full'} size  400, 560, 880, 1040, 1120px
 * @param {React.ReactNode} nav     optional left column, does not scroll with the body
 * @param {React.ReactNode} headerExtra  controls shown in the title bar
 */
export default function GlassDialog({
  open,
  onOpenChange,
  title,
  description,
  size = 'md',
  height,
  nav,
  headerExtra,
  footer,
  dismissible = true,
  closeOnBackdropClick = false,
  closeLabel = 'Close',
  className = '',
  bodyClassName = '',
  children,
  ...props
}) {
  const card = useRef(null)
  const id = useId()
  const close = () => onOpenChange?.(false)

  useEscapeLayer(open, close, dismissible)
  useFocusTrap(card, open)
  useEffect(() => (open ? lockScroll() : undefined), [open])

  if (!open) return null

  // Portalled so no ancestor can clip it or become its containing block.
  return createPortal(
    <div
      className="rc-dialog-scrim"
      onClick={(event) => {
        if (closeOnBackdropClick && dismissible && event.target === event.currentTarget) close()
      }}
    >
      <div
        ref={card}
        role="dialog"
        aria-modal="true"
        aria-labelledby={`${id}-title`}
        aria-describedby={description ? `${id}-description` : undefined}
        tabIndex={-1}
        className={`rc-dialog rc-dialog-${size} ${className}`.trim()}
        style={height ? { height } : undefined}
        {...props}
      >
        {nav && <div className="rc-dialog-nav">{nav}</div>}
        <div className="rc-dialog-main">
          <div className="rc-dialog-header">
            <GlassSurface kind="dialog" />
            <h2 id={`${id}-title`} className="rc-dialog-title">{title}</h2>
            <div className="rc-dialog-header-extra">{headerExtra}</div>
            <button type="button" className="rc-iconbtn rc-control" onClick={close} aria-label={closeLabel} title={closeLabel}>
              <Icon name="close" />
            </button>
          </div>
          <div className={`rc-dialog-body ${bodyClassName}`.trim()}>
            {description && <p id={`${id}-description`} className="rc-dialog-description">{description}</p>}
            {children}
          </div>
          {footer && (
            <div className="rc-dialog-footer">
              <GlassSurface kind="dialog" />
              <div className="rc-dialog-footer-content">{footer}</div>
            </div>
          )}
        </div>
      </div>
    </div>,
    document.body,
  )
}
