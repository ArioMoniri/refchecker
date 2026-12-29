import { useEffect, useState } from 'react'
import Icon from '../common/Icon'
import { Pill } from './AdditionalInfoBar'
import { addSeenReference, lookupSeenReference, removeSeenReference } from '../../utils/api'
import { errorText } from '../../utils/errorText'

/**
 * Whether the library (Seen references) holds this reference.
 *
 * A finished check saves its references there, but one can be missing: removed,
 * cleared, or from a check that was stopped. So nothing is claimed until the
 * reader asks, and then the server answers.
 */
export default function LibraryControl({ reference, checkId }) {
  const [state, setState] = useState(null) // { held, times } once known
  const [busy, setBusy] = useState(null)
  const [failure, setFailure] = useState(null)
  // Another reference in the same row: what was known no longer applies.
  const identity = reference.identity_key || reference.uid || reference.doi || reference.title
  useEffect(() => { setState(null); setFailure(null) }, [identity])

  const ask = async (what, request) => {
    if (busy) return
    setBusy(what); setFailure(null)
    try {
      setState(await request())
    } catch (e) {
      setFailure(errorText(e))
    } finally {
      setBusy(null)
    }
  }
  const lookUp = () => ask('Looking…', async () => {
    const { data } = await lookupSeenReference(reference)
    return { held: !!data?.in_library, times: data?.times_seen || 0 }
  })
  const add = () => ask('Adding…', async () => {
    const { data } = await addSeenReference(reference, checkId || null, null)
    if (!data?.added) throw new Error('This reference has no DOI, arXiv ID or usable title to file it under')
    return { held: true, times: data.times_seen || 1 }
  })
  const remove = () => ask('Removing…', async () => {
    await removeSeenReference(reference)
    return { held: false, times: 0 }
  })

  return (
    <span role="group" aria-label="Library" aria-busy={!!busy || undefined} className="inline-flex flex-wrap items-center gap-1.5">
      {busy ? <Pill>{busy}</Pill>
        : !state ? <Pill onClick={lookUp} title="See whether this reference is in your library of seen references">Library</Pill>
          : state.held ? (
            <>
              <Pill title="Listed under Seen references"><Icon name="check" size={12} />{`In library${state.times > 1 ? `, seen ${state.times} times` : ''}`}</Pill>
              <Pill onClick={remove} title="Remove this reference from the library. It stays in this check.">Remove from library</Pill>
            </>
          ) : (
            <>
              <Pill>Not in library</Pill>
              <Pill onClick={add} title="Save this reference and its result under Seen references">Add to library</Pill>
            </>
          )}
      {failure && <span role="alert" className="text-xs" style={{ color: 'var(--color-error)' }}>{failure}</span>}
    </span>
  )
}
