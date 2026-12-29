import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getResearchRun } from '../../utils/api'
import { useWebSocket } from '../../hooks/useWebSocket'
import { useResearchStore } from '../../stores/useResearchStore'
import { apiError, isActive } from './format'

// Polling is only a fallback for a dropped socket; progress normally arrives
// over the WebSocket.
const POLL_MS = 4000

/**
 * Load one research/benchmark run and keep it live while it runs.
 *
 * Progress streams over the existing /api/ws/{session_id} channel (the run id
 * is the session id): `run_progress` updates the counters in place and
 * `run_finished` reloads the record so the summary and file list appear.
 */
export function useRun(runId) {
  const [run, setRun] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(false)
  const currentId = useRef(runId)

  const reload = useCallback(async () => {
    if (!runId) return null
    try {
      const res = await getResearchRun(runId)
      if (currentId.current === runId) {
        setRun(res.data)
        setError(null)
      }
      return res.data
    } catch (e) {
      if (currentId.current === runId) setError(apiError(e, 'Could not load the run'))
      return null
    }
  }, [runId])

  useEffect(() => {
    currentId.current = runId
    setRun(null)
    setError(null)
    if (!runId) return
    setLoading(true)
    reload().finally(() => setLoading(false))
  }, [runId, reload])

  const handlers = useMemo(() => ({
    onMessage: (message) => {
      if (!message || message.run_id !== runId) return
      if (message.type === 'run_progress') {
        setRun((prev) => (prev ? { ...prev, status: 'running', progress: message.progress } : prev))
      } else if (message.type === 'run_started') {
        setRun((prev) => (prev ? { ...prev, status: 'running' } : prev))
      } else if (message.type === 'run_finished') {
        reload()
      }
    },
  }), [runId, reload])

  const { connect, disconnect } = useWebSocket(runId, handlers)
  const active = isActive(run)

  useEffect(() => {
    if (!active) return undefined
    connect()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return
      reload()
    }, POLL_MS)
    return () => {
      clearInterval(timer)
      disconnect()
    }
  }, [active, connect, disconnect, reload])

  const setShownRun = useResearchStore((s) => s.setShownRun)
  useEffect(() => { setShownRun(run) }, [run, setShownRun])

  return { run, setRun, error, loading, reload }
}
