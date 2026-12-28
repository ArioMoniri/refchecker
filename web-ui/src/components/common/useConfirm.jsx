import { useCallback, useEffect, useRef, useState } from 'react'
import ConfirmDialog from './ConfirmDialog'

/**
 * Promise-based confirm.
 *
 *   const [confirm, confirmDialog] = useConfirm()
 *   if (!await confirm({ title: 'Delete this run?', actionLabel: 'Delete run', destructive: true })) return
 *   ...
 *   return <>{confirmDialog}...</>
 */
export function useConfirm() {
  const [request, setRequest] = useState(null)
  const [open, setOpen] = useState(false)
  const pending = useRef(null)

  const settle = useCallback((answer) => {
    setOpen(false)
    pending.current?.(answer)
    pending.current = null
  }, [])

  // Leaving the screen answers "no" rather than leaving the caller waiting.
  useEffect(() => () => { pending.current?.(false) }, [])

  const confirm = useCallback((options) => new Promise((resolve) => {
    pending.current?.(false)
    pending.current = resolve
    setRequest(options)
    setOpen(true)
  }), [])

  const element = request ? (
    <ConfirmDialog
      {...request}
      open={open}
      onConfirm={() => settle(true)}
      onCancel={() => settle(false)}
    />
  ) : null

  return [confirm, element]
}
