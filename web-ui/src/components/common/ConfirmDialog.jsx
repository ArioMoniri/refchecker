import { useEffect, useRef } from 'react'
import { Dialog } from 'glisse'
import Button from './Button'

/**
 * One question, in glisse's native modal dialog. "Cancel" has the first focus,
 * so Enter never deletes anything by accident.
 */
export default function ConfirmDialog({
  open,
  title,
  description,
  actionLabel = 'Continue',
  destructive = false,
  onConfirm,
  onCancel,
}) {
  const cancel = useRef(null)
  useEffect(() => {
    if (open) cancel.current?.focus()
  }, [open])

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => { if (!next) onCancel?.() }}
      title={title}
      description={description || undefined}
      className="rc-confirm"
      data-glisse-refraction="off"
      actions={(
        <>
          <button ref={cancel} type="button" className="rc-btn rc-btn-secondary rc-control" onClick={onCancel}>Cancel</button>
          <Button variant={destructive ? 'danger' : 'primary'} size="form" onClick={onConfirm}>{actionLabel}</Button>
        </>
      )}
    />
  )
}
