import { useEffect, useRef, useState } from 'react'
import Button from '../common/Button'
import { SUPPORTED_FILES } from './model'

/** Button and drop area for several files. Desktop drops arrive as an event from GlobalDropZone. */
export default function FilePicker({ onFiles, label = 'Add files', hint }) {
  const input = useRef(null)
  const [over, setOver] = useState(false)
  const handler = useRef(onFiles)
  useEffect(() => { handler.current = onFiles }, [onFiles])

  useEffect(() => {
    const fromDesktop = (event) => handler.current(event.detail?.files || [])
    window.addEventListener('refchecker:curator-files', fromDesktop)
    return () => window.removeEventListener('refchecker:curator-files', fromDesktop)
  }, [])

  return (
    <div
      onDragOver={(e) => { e.preventDefault(); setOver(true) }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); onFiles(Array.from(e.dataTransfer?.files || [])) }}
      className="flex flex-wrap items-center gap-3 rounded-lg px-3 py-2"
      style={{ border: `1px dashed ${over ? 'var(--color-accent)' : 'var(--color-border)'}`, backgroundColor: over ? 'var(--color-bg-tertiary)' : 'transparent' }}
    >
      <Button type="button" variant="outline" size="sm" onClick={() => input.current?.click()}>{label}</Button>
      <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{hint || 'Or drop PDF, XML, XLSX or CSV files here.'}</span>
      <input ref={input} type="file" multiple hidden accept={SUPPORTED_FILES.join(',')} aria-label={label} data-testid="file-input"
        onChange={(e) => { onFiles(Array.from(e.target.files || [])); e.target.value = '' }} />
    </div>
  )
}
