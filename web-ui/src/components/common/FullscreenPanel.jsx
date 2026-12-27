import { useRef } from 'react'
import { createPortal } from 'react-dom'
import { useEscapeLayer, useFocusTrap } from './layers'

/**
 * A panel that takes the whole window (graphs). Solid: a drawing needs a calm,
 * predictable background. `toolbar` is the bar across the top.
 */
export default function FullscreenPanel({ label, onClose, toolbar, children }) {
  const root = useRef(null)
  useEscapeLayer(true, onClose)
  useFocusTrap(root, true)
  return createPortal(
    <div
      ref={root}
      role="dialog"
      aria-modal="true"
      aria-label={label}
      tabIndex={-1}
      className="fixed inset-0"
      style={{ background: 'var(--color-bg-primary)', zIndex: 'var(--z-dialog)', outline: 'none' }}
    >
      <div
        className="absolute top-0 left-0 right-0 z-20 flex items-center justify-between gap-3 px-4 border-b"
        style={{ height: 52, background: 'var(--color-surface)' }}
      >
        {toolbar}
      </div>
      {children}
    </div>,
    document.body,
  )
}
