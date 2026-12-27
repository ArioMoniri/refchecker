import { useCallback, useEffect, useRef, useState } from 'react'
import {
  getCitationCheck, removeReferenceFulltext, setClaimReview, startCitationCheck, stopCitationCheck, uploadReferenceFulltext,
} from '../../utils/api'
import { collectLlmRequestFields } from '../../utils/llmRequestFields'
import { errorText } from './citationCheck'

const POLL_MS = 1500

/** State of one check's citation check. Polls only while a run is active. */
export function useCitationCheck(checkId) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [offline, setOffline] = useState(false)
  const [starting, setStarting] = useState(false)
  const version = useRef(null)
  const alive = useRef(true)

  const load = useCallback(async (since) => {
    const response = await getCitationCheck(checkId, since)
    if (!alive.current) return
    setOffline(false)
    if (response.data.unchanged) return
    version.current = response.data.version
    setData(response.data)
    setError(null)
  }, [checkId])

  const refresh = useCallback(async () => {
    try {
      await load()
    } catch (e) {
      if (alive.current) setError(errorText(e, 'The results could not be loaded. Try again.'))
    }
  }, [load])

  useEffect(() => {
    alive.current = true
    if (checkId && checkId > 0) refresh()
    return () => { alive.current = false }
  }, [checkId, refresh])

  const active = Boolean(data?.active)
  useEffect(() => {
    if (!active) return undefined
    let timer = 0
    let ended = false
    const tick = async () => {
      try {
        await load(version.current)
      } catch {
        if (!ended && alive.current) setOffline(true)
      }
      if (!ended) timer = setTimeout(tick, POLL_MS)
    }
    timer = setTimeout(tick, POLL_MS)
    return () => { ended = true; clearTimeout(timer) }
  }, [active, load])

  const start = useCallback(async (options = {}) => {
    setStarting(true)
    setError(null)
    try {
      const { fields } = collectLlmRequestFields()
      await startCitationCheck(checkId, {
        llm_config_id: fields.llm_config_id, llm_provider: fields.llm_provider, llm_model: fields.llm_model,
        api_key: fields.api_key, ...options,
      })
      await load()
      return true
    } catch (e) {
      if (alive.current) setError(errorText(e, 'The check could not be started. Try again.'))
      return false
    } finally {
      if (alive.current) setStarting(false)
    }
  }, [checkId, load])

  const stop = useCallback(async () => {
    setData((current) => (current ? { ...current, stopping: true } : current))
    try {
      await stopCitationCheck(checkId)
    } catch (e) {
      if (!alive.current) return
      setData((current) => (current ? { ...current, stopping: false } : current))
      setError(errorText(e, 'The check could not be stopped. Try again.'))
    }
  }, [checkId])

  /** Saves the mark first and shows it after; returns false when it was not saved. */
  const review = useCallback(async (claim, reviewed) => {
    try {
      const response = await setClaimReview(checkId, claim.id, { reviewed, result_hash: claim.result_hash })
      setData((current) => {
        if (!current) return current
        const reviews = { ...current.reviews }
        if (response.data.review) reviews[claim.id] = response.data.review
        else delete reviews[claim.id]
        return { ...current, reviews }
      })
      return true
    } catch (e) {
      setError(errorText(e, 'Could not save. Try again.'))
      return false
    }
  }, [checkId])

  const upload = useCallback(async (refId, file, confirmed) => {
    const response = await uploadReferenceFulltext(checkId, refId, file, confirmed)
    if (response.data.stored) await load()
    return response.data
  }, [checkId, load])

  const removeUpload = useCallback(async (refId) => {
    await removeReferenceFulltext(checkId, refId)
    await load()
  }, [checkId, load])

  return { data, error, offline, starting, refresh, start, stop, review, upload, removeUpload, clearError: () => setError(null) }
}
