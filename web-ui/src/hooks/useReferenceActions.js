import { useEffect, useRef, useState } from 'react'
import {
  addReferenceToCheck,
  removeReferenceFromCheck,
  suggestAlternativeReference,
  verifyReferenceInCheck,
} from '../utils/api'
import { useHistoryStore } from '../stores/useHistoryStore'
import { useCheckStore } from '../stores/useCheckStore'
import { useRecheckStore, useRunningRechecks } from '../stores/useRecheckStore'
import { refNumber, refRequestId } from '../utils/referenceIdentity'

/** Why a request failed, in words for the reader. */
export function failureReason(error) {
  if (error?.code === 'ECONNABORTED') return 'The server did not answer in time. It may still finish: open the check again later to see.'
  const detail = error?.response?.data?.detail
  return (typeof detail === 'string' && detail) || error?.message || ''
}

/**
 * Replace one row of one check in whatever holds it. Row numbers mean nothing
 * for another check, and the reader may have opened one since.
 */
export function patchReferenceRow(checkId, refId, update) {
  useHistoryStore.getState().patchReference?.(checkId, refId, update)
  const live = useCheckStore.getState()
  if (live.currentCheckId === checkId) live.patchReference?.(refId, update)
}

const EMPTY_NEW = { title: '', authors: '', year: '', venue: '', doi: '', arxiv_id: '' }
const trimmed = (value) => String(value ?? '').trim() || null
// What the paper itself says about a reference. Verifying it again cannot bring
// these back, so Undo returns them with it.
const FROM_THE_PAPER = ['original_reference', 'citation_contexts', 'citation_context', 'citation_count', 'cited_before_fix']

// Add/remove an ident from a Set state without mutating the previous value
// (zustand-style immutable update so React re-renders pick it up).
const enterBusy = (setter, ident) =>
  setter(prev => {
    const next = new Set(prev)
    next.add(ident)
    return next
  })
const leaveBusy = (setter, ident) =>
  setter(prev => {
    const next = new Set(prev)
    next.delete(ident)
    return next
  })

export default function useReferenceActions() {
  const selectedCheckId = useHistoryStore(s => s.selectedCheckId)
  // Per-action in-flight tracking, so Re-verify and Suggest-alternative
  // (and Remove) on the same row don't clobber each other's busy
  // indicators when the user fires them concurrently (#18). Each Set
  // holds the rows (check and reference) currently running that action.
  // Re-verify is tracked in useRecheckStore, shared with the corrections.
  const [suggestBusy, setSuggestBusy] = useState(() => new Set())
  const [removeBusy, setRemoveBusy] = useState(() => new Set())
  // Global busy slot: '__add__' while Add-reference is in flight,
  // '__restore__' during Undo, null otherwise. Kept separate from the
  // per-row sets so per-row ops survive a parallel Undo.
  const [globalBusy, setGlobalBusy] = useState(null)
  const [showAdd, setShowAdd] = useState(false)
  const [newRef, setNewRef] = useState(EMPTY_NEW)
  const [suggestFor, setSuggestFor] = useState(null)
  // Track the most-recently-started Suggest so a slow earlier request
  // can't clobber the panel after the user moved on to a newer one.
  const latestSuggestRef = useRef(null)
  // Session-local "trash" so the user can Undo a removal. Scoped to the
  // currently-selected check — switching checks discards the trash.
  const [removedRefs, setRemovedRefs] = useState([])

  // What went wrong (or why nothing happened) with the last action:
  // {tone: 'error'|'info', text, refId}. With a refId the view shows it in that
  // row, where the reader clicked; without one, above the list.
  const [ownNotice, setOwnNotice] = useState(null)
  const notStored = useRecheckStore(s => s.notStored[selectedCheckId])
  const notice = notStored ? { tone: 'error', text: notStored.join(' ') } : ownNotice
  const setNotice = (next) => {
    useRecheckStore.getState().clearNotStored(selectedCheckId)
    setOwnNotice(next)
  }
  const rechecks = useRunningRechecks(selectedCheckId)
  const rowKey = (ident) => `${selectedCheckId}:${ident}`
  // Every handler closes over the check it was started in. A panel, notice or
  // undo entry that arrives after the reader opened another check is dropped:
  // there it would name, and act on, a different reference.
  const isStillOpen = () => useHistoryStore.getState().selectedCheckId === selectedCheckId
  const fail = (what, e, refId = null) => {
    if (!isStillOpen()) return
    const reason = failureReason(e)
    setNotice({ tone: 'error', text: reason ? `${what}. ${reason}` : `${what}.`, refId })
  }

  useEffect(() => {
    setRemovedRefs([])
    setOwnNotice(null)
    setSuggestFor(null)
  }, [selectedCheckId])

  const reloadCheck = async () => {
    // The reader may have moved on to another check during a slow request.
    if (!selectedCheckId || !isStillOpen()) return
    // Force refetch — the store short-circuits same-id selects, but after a
    // Re-verify we need the freshly-updated reference list so the
    // HealthBadge + Summary tiles recompute against the new statuses.
    await useHistoryStore.getState().selectCheck?.(selectedCheckId, { force: true })
    // A check run in this session is drawn from the live store.
    const refreshed = useHistoryStore.getState().selectedCheck
    if (refreshed?.id === selectedCheckId) useCheckStore.getState().syncFromDetail?.(refreshed)
  }

  /**
   * The server refused to store an answer because the reference was removed or
   * changed meanwhile. Say so above the list, as the row may be gone, and show
   * what is stored. Returns false for any other failure.
   */
  const reportNotStored = async (e, title) => {
    if (e?.response?.status !== 409) return false
    useRecheckStore.getState().reportNotStored(selectedCheckId, `${title || 'Reference without a title'}: ${failureReason(e)}`)
    await reloadCheck()
    return true
  }

  /** Add one reference: `entry` is what the form shows, with authors as a list. */
  const handleAddRef = async (entry) => {
    if (!selectedCheckId) return null
    setNotice(null)
    setGlobalBusy('__add__')
    try {
      const res = await addReferenceToCheck(selectedCheckId, {
        title: trimmed(entry.title),
        authors: entry.authors?.length ? entry.authors : null,
        year: Number(entry.year) || null,
        venue: trimmed(entry.venue),
        doi: trimmed(entry.doi),
        arxiv_id: trimmed(entry.arxiv_id),
        cited_url: trimmed(entry.cited_url),
      })
      const addedId = res?.data?.reference?.uid ?? res?.data?.reference?.id ?? null
      if (isStillOpen()) { setShowAdd(false); setNewRef(EMPTY_NEW) }
      // Kick off live re-verification on the new ref so the UI doesn't
      // sit on a permanent 'pending'.
      if (addedId != null) {
        try {
          await verifyReferenceInCheck(selectedCheckId, String(addedId))
        } catch {
          /* server may not support it yet; reload still surfaces the row */
        }
      }
      await reloadCheck()
      return addedId
    } catch (e) {
      // R17 (G3) — the backend rejects a duplicate with 409 and a friendly
      // top-level envelope ({duplicate, existing_index, message}). Surface
      // "already reference [N]" instead of a generic "Add failed".
      const r = e?.response
      if (r?.status === 409 && r?.data?.duplicate) {
        if (isStillOpen()) setNotice({ tone: 'info', text: r.data.message || `Already reference [${r.data.existing_index}] in this check.` })
        return null
      }
      fail("Couldn't add the reference", e)
      return null
    } finally {
      setGlobalBusy(null)
    }
  }

  const handleRemoveRef = async (ref, i) => {
    if (!selectedCheckId) return
    setNotice(null)
    const ident = refRequestId(ref, i)
    enterBusy(setRemoveBusy, rowKey(ident))
    // Snapshot the ref so Undo can re-create it. We stash the metadata
    // the add endpoint needs, plus a synthetic key so the UI can render
    // a stable list of removed items.
    const snapshot = {
      _stashKey: `${ident}-${Date.now()}`,
      // The 0-based place in the whole list, not in a filtered one, so Undo
      // puts the reference back where it was.
      _originalPosition: refNumber(ref, i) - 1,
      uid: ref.uid,
      title: ref.title || '',
      // Kept as a list: a name can contain a comma ("Roe, J.").
      authors: ref.authors || [],
      year: ref.year ?? '',
      doi: ref.doi || '',
      arxiv_id: ref.arxiv_id || '',
      venue: ref.venue || '',
      cited_url: ref.cited_url || '',
      fromPaper: Object.fromEntries(FROM_THE_PAPER.filter((field) => ref[field]).map((field) => [field, ref[field]])),
    }
    // Drop the row at once, from the store that draws it, and keep both lists
    // so a refused delete can put it back.
    const live = useCheckStore.getState()
    const isLive = live.currentCheckId === selectedCheckId
    const checkBefore = useHistoryStore.getState().selectedCheck
    const refsBefore = live.references
    if (isLive) live.removeReference(ident)
    useHistoryStore.getState().optimisticRemoveReference?.(selectedCheckId, ident)
    try {
      await removeReferenceFromCheck(selectedCheckId, ident)
      if (isStillOpen()) setRemovedRefs(prev => [snapshot, ...prev])
      await reloadCheck()
    } catch (e) {
      if (isLive && useCheckStore.getState().currentCheckId === selectedCheckId) useCheckStore.setState({ references: refsBefore })
      if (checkBefore?.id === selectedCheckId && isStillOpen()) {
        useHistoryStore.setState({ selectedCheck: checkBefore })
      }
      fail("Couldn't remove this reference", e, ident)
    } finally {
      leaveBusy(setRemoveBusy, rowKey(ident))
    }
  }

  const handleRestoreRef = async (snapshot) => {
    if (!selectedCheckId || !snapshot) return
    setNotice(null)
    setGlobalBusy('__restore__')
    // Optimistic put-back: drop a placeholder row into the live
    // checkStore *immediately* so the user sees the restore instantly
    // instead of staring at a spinning button for the 5-10s the
    // network roundtrip + re-verify takes.
    const optimisticId = `restoring-${snapshot._stashKey}`
    const authorsArr = Array.isArray(snapshot.authors)
      ? snapshot.authors
      : snapshot.authors.split(',').map(s => s.trim()).filter(Boolean)
    const placeholder = {
      id: optimisticId,
      title: snapshot.title || '',
      authors: authorsArr,
      year: snapshot.year || null,
      doi: snapshot.doi || null,
      arxiv_id: snapshot.arxiv_id || null,
      venue: snapshot.venue || null,
      status: 'pending',
      errors: [],
      warnings: [],
      suggestions: [],
    }
    const isLive = useCheckStore.getState().currentCheckId === selectedCheckId
    if (isLive) useCheckStore.getState().restoreReference(placeholder, snapshot._originalPosition)
    // Pop from the trash strip right away — user sees the placeholder
    // in the list and the trash entry gone in the same render.
    setRemovedRefs(prev => prev.filter(r => r._stashKey !== snapshot._stashKey))
    try {
      const res = await addReferenceToCheck(selectedCheckId, {
        title: (snapshot.title || '').trim() || null,
        authors: authorsArr.length ? authorsArr : null,
        year: snapshot.year ? parseInt(snapshot.year, 10) : null,
        doi: (snapshot.doi || '').trim() || null,
        arxiv_id: (snapshot.arxiv_id || '').trim() || null,
        venue: (snapshot.venue || '').trim() || null,
        cited_url: snapshot.cited_url || null,
        from_paper: snapshot.fromPaper,
        // The same reference as before, so an answer still on its way finds it.
        uid: snapshot.uid || null,
        // Send the original position so the backend inserts there,
        // not at the bottom. Falls back to append when None.
        insert_at_index: typeof snapshot._originalPosition === 'number' ? snapshot._originalPosition : null,
      })
      const addedId = res?.data?.reference?.uid ?? res?.data?.reference?.id ?? null
      // Re-verify runs in the background; the row reads "Not checked" until its
      // result is here.
      if (addedId != null) {
        verifyReferenceInCheck(selectedCheckId, String(addedId)).then(reloadCheck, (e) => reportNotStored(e, snapshot.title))
      }
      // reload picks up the real persisted row (with the server-assigned
      // manual-XXX id) and replaces our placeholder.
      await reloadCheck()
    } catch (e) {
      // Roll back the optimistic restore and put the ref back in the trash.
      if (isLive) useCheckStore.getState().removeReference(optimisticId)
      if (isStillOpen()) setRemovedRefs(prev => [snapshot, ...prev])
      fail("Couldn't restore the reference", e)
    } finally {
      setGlobalBusy(null)
    }
  }

  const clearRemovedRefs = () => setRemovedRefs([])

  const handleSuggestAlt = async (ref, i) => {
    if (!selectedCheckId) return
    setNotice(null)
    const ident = refRequestId(ref, i)
    enterBusy(setSuggestBusy, rowKey(ident))
    latestSuggestRef.current = rowKey(ident)
    try {
      const res = await suggestAlternativeReference(selectedCheckId, ident)
      // Discard the result if the user has since started a newer Suggest
      // (e.g. clicked Suggest on a different row while this one was slow).
      // Without this, a slower earlier response can overwrite the panel
      // the user is actively reading.
      if (isStillOpen() && latestSuggestRef.current === rowKey(ident)) {
        setSuggestFor({ ref_id: ident, candidates: res.data?.candidates || [] })
      }
    } catch (e) {
      fail("Couldn't look for alternatives", e, ident)
    } finally {
      leaveBusy(setSuggestBusy, rowKey(ident))
    }
  }

  const handleReverify = async (ref, i) => {
    const ident = refRequestId(ref, i)
    const { isRunning, start, finish } = useRecheckStore.getState()
    if (!selectedCheckId || isRunning(selectedCheckId, ident)) return
    setNotice(null)
    start(selectedCheckId, ident)
    try {
      await verifyReferenceInCheck(selectedCheckId, ident)
      await reloadCheck()
    } catch (e) {
      if (!await reportNotStored(e, ref.title)) fail("Couldn't re-verify this reference", e, ident)
    } finally {
      finish(selectedCheckId, ident)
    }
  }

  // Back-compat: a few callers (AddReferencePanel) still expect a single
  // `busyKey` string. Map the global slot onto it so '__add__'/'__restore__'
  // sentinels keep working without touching those components.
  const busyKey = globalBusy

  const isReverifying = (ident) => rechecks.isRunning(ident)
  const isSuggesting = (ident) => suggestBusy.has(rowKey(ident))
  const isRemoving = (ident) => removeBusy.has(rowKey(ident))

  return {
    selectedCheckId,
    busyKey,
    globalBusy,
    showAdd,
    setShowAdd,
    newRef,
    setNewRef,
    suggestFor,
    setSuggestFor,
    handleAddRef,
    handleRemoveRef,
    handleSuggestAlt,
    handleReverify,
    removedRefs,
    handleRestoreRef,
    clearRemovedRefs,
    isReverifying,
    isSuggesting,
    isRemoving,
    notice,
    clearNotice: () => setNotice(null),
    reportNotStored,
  }
}
