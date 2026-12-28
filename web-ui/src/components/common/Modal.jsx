import GlassDialog from './GlassDialog'

const SIZES = { sm: 'sm', md: 'md', lg: 'md', xl: 'lg' }

/**
 * The original modal API, kept for its callers. It is a thin adapter over
 * GlassDialog; new code should use GlassDialog directly.
 */
export default function Modal({
  isOpen,
  onClose,
  title,
  children,
  size = 'md',
  closeOnBackdropClick = false,
  closeOnEscape = true,
}) {
  return (
    <GlassDialog
      open={isOpen}
      onOpenChange={(next) => { if (!next) onClose() }}
      title={title}
      size={SIZES[size] || 'md'}
      dismissible={closeOnEscape}
      closeOnBackdropClick={closeOnBackdropClick}
      closeLabel="Close modal"
    >
      {children}
    </GlassDialog>
  )
}
