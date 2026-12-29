import { useRef, useState } from 'react'

/**
 * The name of a check or a batch while it is being edited.
 * Enter and leaving the field save once; Escape never saves, although removing
 * the field also takes the focus away from it.
 */
export default function RenameField({ value, label, onSave, onCancel }) {
  const [text, setText] = useState(value)
  const finished = useRef(false)

  const finish = (save) => {
    if (finished.current) return
    finished.current = true
    const next = text.trim()
    if (save && next && next !== value) onSave(next)
    else onCancel()
  }

  return (
    <input
      type="text"
      value={text}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => finish(true)}
      onKeyDown={(e) => {
        if (e.key === 'Enter') finish(true)
        else if (e.key === 'Escape') { e.stopPropagation(); finish(false) }
      }}
      onClick={(e) => e.stopPropagation()}
      autoFocus
      aria-label={label}
      className="rc-input"
      style={{ height: 28 }}
    />
  )
}
