import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { getDataset, getDatasetRows, getFullText } from '../../utils/api'
import { useWebSocket } from '../../hooks/useWebSocket'
import { apiError, isActive } from '../Research/format'

const POLL_MS = 4000

/**
 * One full-text or dataset run, kept live while it works.
 *
 * Progress arrives over the existing WebSocket; every few seconds the run is
 * also read again, which covers a dropped connection. Dataset rows are loaded
 * once and then per finished paper.
 */
export function useCurationRun(kind, runId) {
  const [run, setRun] = useState(null)
  const [rows, setRows] = useState({})
  const [error, setError] = useState(null)
  const [offline, setOffline] = useState(false)
  const current = useRef(runId)
  const loadedRows = useRef({})

  const loadRows = useCallback(async (paperId) => {
    const res = await getDatasetRows(runId, paperId)
    if (current.current !== runId) return
    setRows((previous) => ({ ...previous, ...Object.fromEntries(res.data.papers.map((p) => [p.paper_id, p.rows])) }))
  }, [runId])

  const reload = useCallback(async () => {
    if (!runId) return
    try {
      const res = await (kind === 'dataset' ? getDataset(runId) : getFullText(runId))
      if (current.current !== runId) return
      setRun(res.data)
      setError(null)
      if (kind === 'dataset') {
        const changed = res.data.papers.filter((p) => loadedRows.current[p.paper_id] !== `${p.status}:${p.rows}`)
        res.data.papers.forEach((p) => { loadedRows.current[p.paper_id] = `${p.status}:${p.rows}` })
        if (changed.some((p) => p.rows)) await loadRows(changed.length === 1 ? changed[0].paper_id : undefined)
      }
    } catch (e) {
      if (current.current === runId) setError(apiError(e, 'The run could not be loaded'))
    }
  }, [kind, runId, loadRows])

  useEffect(() => {
    current.current = runId
    loadedRows.current = {}
    setRun(null); setRows({}); setError(null); setOffline(false)
    reload()
  }, [runId, reload])

  const handlers = useMemo(() => ({
    onOpen: () => setOffline(false),
    onClose: () => setOffline(true),
    onMessage: (message) => {
      if (message?.run_id !== runId) return
      if (message.type === 'run_progress') {
        setRun((previous) => (previous ? { ...previous, status: 'running', progress: message.progress } : previous))
        if (message.progress?.finished_paper) reload()
      } else if (message.type === 'run_finished') reload()
    },
  }), [runId, reload])
  const { connect, disconnect } = useWebSocket(runId, handlers)
  const active = isActive(run)

  useEffect(() => {
    if (!active) return undefined
    connect()
    const timer = setInterval(() => { if (document.visibilityState !== 'hidden') reload() }, POLL_MS)
    return () => { clearInterval(timer); disconnect(); setOffline(false) }
  }, [active, connect, disconnect, reload])

  return { run, rows, error, active, offline: offline && active, reload }
}
