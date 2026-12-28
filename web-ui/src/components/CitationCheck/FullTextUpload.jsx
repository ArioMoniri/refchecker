import { useEffect, useRef, useState } from 'react'
import { errorText } from './citationCheck'

/** Give the check a PDF for one reference. A file without the reference's title needs a second yes. */
export default function FullTextUpload({ refId, upload, onUpload, onRemove, onStored, disabled, maxMb, claimCount, hasModel }) {
  const input = useRef(null)
  const [state, setState] = useState({ busy: null, message: null, error: null, unsure: null })
  const [over, setOver] = useState(false)
  const [removing, setRemoving] = useState(false)
  const box = useRef(null)
  const question = useRef(null)
  const choose = useRef(null)
  useEffect(() => { if (removing) question.current?.focus() }, [removing])

  const send = async (file, confirmed = false) => {
    if (!file) return
    if (!/\.pdf$/i.test(file.name) || file.size > maxMb * 1024 * 1024) {
      setState({ busy: null, message: null, error: `Choose a PDF under ${maxMb} MB.`, unsure: null })
      return
    }
    setState({ busy: file.name, message: null, error: null, unsure: null })
    box.current?.focus({ preventScroll: true })          // the button that was used is off while the file is read
    try {
      const result = await onUpload(refId, file, confirmed)
      if (result.needs_confirmation) {
        setState({ busy: null, message: null, error: null, unsure: { file, detail: result.detail } })
        return
      }
      const again = `Checking ${claimCount} ${claimCount === 1 ? 'claim' : 'claims'} again.`
      setState({ busy: null, error: null, unsure: null, message: hasModel && claimCount ? `Read ${result.pages} pages. ${again}` : 'Saved. Claims will use it in the next check.' })
      onStored?.()
    } catch (e) {
      setState({ busy: null, message: null, unsure: null, error: errorText(e, 'The file could not be uploaded. Try again.') })
    }
  }

  const remove = async () => {
    setRemoving(false)
    try {
      await onRemove(refId)
      setState({ busy: null, error: null, unsure: null, message: 'File removed. Check the claims again to update them.' })
      choose.current?.focus()
    } catch (e) {
      setState({ busy: null, message: null, unsure: null, error: errorText(e, 'The file could not be removed. Try again.') })
    }
  }

  return (
    <div
      ref={box}
      tabIndex={-1}
      role="group"
      aria-label="Full text"
      className="cc-drop"
      data-over={over || undefined}
      onDragOver={(event) => { event.preventDefault(); setOver(true) }}
      onDragLeave={() => setOver(false)}
      onDrop={(event) => { event.preventDefault(); event.stopPropagation(); setOver(false); if (!disabled) send(event.dataTransfer.files?.[0]) }}
    >
      <input ref={input} type="file" accept="application/pdf,.pdf" hidden data-testid={`cc-file-${refId}`} onChange={(event) => { send(event.target.files?.[0]); event.target.value = '' }} />
      {upload && <p style={{ marginBottom: 8, overflowWrap: 'anywhere' }}>{`Using ${upload.filename}${upload.pages ? `, ${upload.pages} pages` : ''}.`}</p>}
      <div className="cc-actions">
        <button ref={choose} type="button" className="cc-button" disabled={disabled || Boolean(state.busy)} onClick={() => input.current?.click()}>
          {upload ? 'Replace the file' : 'Upload the full text'}
        </button>
        {upload && !removing && <button type="button" className="cc-button" disabled={disabled} onClick={() => setRemoving(true)}>Remove file</button>}
      </div>
      {removing && (
        <div ref={question} tabIndex={-1} role="group" aria-label="Remove file" style={{ marginTop: 8, outline: 'none' }}>
          <p>Remove this file? Claims checked with it will need to be checked again.</p>
          <div className="cc-actions" style={{ marginTop: 8 }}>
            <button type="button" className="cc-button" onClick={remove}>Remove</button>
            <button type="button" className="cc-button" onClick={() => { setRemoving(false); choose.current?.focus() }}>Keep it</button>
          </div>
        </div>
      )}
      <p className="cc-small cc-secondary" style={{ marginTop: 6 }}>
        {disabled ? 'Files can be added when the check is not running.' : `PDF, up to ${maxMb} MB. Kept with this check and used only for this reference.`}
      </p>
      <div role="status">
        {state.busy && `Reading ${state.busy}`}
        {state.message}
      </div>
      {state.error && <p role="alert">{state.error}</p>}
      {state.unsure && (
        <div role="alert" style={{ marginTop: 8 }}>
          <p>{state.unsure.detail}</p>
          <div className="cc-actions" style={{ marginTop: 8 }}>
            <button type="button" className="cc-button" onClick={() => send(state.unsure.file, true)}>Use it anyway</button>
            <button type="button" className="cc-button" onClick={() => input.current?.click()}>Choose another file</button>
          </div>
        </div>
      )}
    </div>
  )
}
