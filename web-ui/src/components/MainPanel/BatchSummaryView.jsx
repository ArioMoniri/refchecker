import { useEffect, useMemo, useState, useCallback, useRef } from 'react'
import { useHistoryStore } from '../../stores/useHistoryStore'
import * as api from '../../utils/api'
import { logger } from '../../utils/logger'
import { openExternal } from '../../utils/tauriBridge'
import PresenceAvatars from '../Presence/PresenceAvatars'
import { formatCost, formatCostLabel, formatTokens } from '../../utils/usageFormat'
import { plural } from '../../utils/formatters'
import { VERDICTS } from '../../utils/verdicts'
import { errorText } from '../../utils/errorText'
import Icon, { Spinner } from '../common/Icon'
import Notice from '../common/Notice'
import StatusMark from '../common/StatusMark'
import lazyPanel from '../common/lazyPanel'
import { useConfirm } from '../common/useConfirm'

const ShareModal = lazyPanel(() => import('../Modals/ShareModal'), { overlay: true })

/**
 * Batch summary view (v0.7.45) — the dedicated MainPanel page that
 * opens when the user clicks a batch row in the sidebar.
 *
 * Surfaces:
 *  - Aggregate counters across every child paper (errors, warnings,
 *    hallucinations, unverified, verified-clean)
 *  - Total LLM budget + token spend across the batch (from the
 *    `/batch/{batch_id}/llm-usage` aggregator that v0.7.45 added)
 *  - Per-paper row list with status badge, ref count, error/halluc
 *    counts, and an Open button that drills into the standard
 *    check view (preserves selectedBatchId so the per-paper view
 *    shows "← Back to batch")
 *  - Cancel All button for in-progress batches
 *  - Auto-refresh while any child is in_progress so the user sees
 *    progress without manually reloading
 */

// References, not issues: a reference with two errors is one reference, as in
// the paper's own Summary.
const refsWithErrors = (c) => c.refs_with_errors ?? c.errors_count ?? 0
const refsWithWarnings = (c) => c.refs_with_warnings_only ?? c.warnings_count ?? 0

const RUN_STATUS = {
  completed: { label: 'Completed', color: 'var(--color-text-secondary)' },
  in_progress: { label: 'In progress', color: 'var(--color-text-primary)' },
  error: { label: 'Check failed', color: 'var(--color-error)' },
  cancelled: { label: 'Cancelled', color: 'var(--color-warning)' },
  queued: { label: 'Waiting', color: 'var(--color-text-muted)' },
}

// Hoisted to module scope: a pure presentational toggle that reads everything
// from props. Defining it inside the render body re-creates the component type
// every render, which remounts the subtree each time.
function Chip({ status, label, value, active, onClick, title }) {
  const verdict = status ? VERDICTS[status] : null
  return (
    <button
      type="button"
      onClick={onClick}
      title={title}
      aria-pressed={active}
      aria-label={`${value} ${label}`}
      className="rc-verdict rc-control no-hover-fx"
      style={{
        borderRadius: 'var(--control-radius)',
        '--verdict': verdict?.color || 'var(--color-accent)',
        '--verdict-bg': verdict?.bg || 'var(--color-accent-muted)',
      }}
    >
      {status && <StatusMark status={status} size={16} decorative />}
      <span className="rc-verdict-count">{value}</span>
      <span className="rc-verdict-label">{label}</span>
    </button>
  )
}

export default function BatchSummaryView() {
  const selectedBatch = useHistoryStore(s => s.selectedBatch)
  const isLoadingBatch = useHistoryStore(s => s.isLoadingBatch)
  const batchError = useHistoryStore(s => s.batchError)
  const selectedBatchId = useHistoryStore(s => s.selectedBatchId)
  const selectBatch = useHistoryStore(s => s.selectBatch)
  const openBatchChild = useHistoryStore(s => s.openBatchChild)
  const [usage, setUsage] = useState({ input_tokens: 0, output_tokens: 0, cost_usd: 0, by_flow: {}, per_check: {} })
  const [isCancelling, setIsCancelling] = useState(false)
  const [filter, setFilter] = useState('all') // all | error | hallucinated | in_progress | completed
  const [showShare, setShowShare] = useState(false)
  // R26: teams the current user can share this batch with, and the team the
  // batch is currently shared with (from the summary). Empty when not in
  // multi-user mode, which hides the control entirely.
  const [myTeams, setMyTeams] = useState([])
  const [sharedTeamId, setSharedTeamId] = useState(null)
  const [shareBusy, setShareBusy] = useState(false)
  const [problem, setProblem] = useState(null)
  const [confirm, confirmDialog] = useConfirm()

  const batchId = selectedBatch?.batch_id
  const checks = selectedBatch?.checks || []

  // Per-status aggregates. Walks every child once and tallies into
  // the buckets the user asked about, including hallucination /
  // fabrication counts (refs with hallucination_assessment LIKELY).
  const agg = useMemo(() => {
    let total = 0, completed = 0, inProgress = 0, errored = 0, cancelled = 0
    let totalRefs = 0, errorsRefs = 0, warningsRefs = 0, hallucRefs = 0, unverifiedRefs = 0, verifiedRefs = 0
    let aiHigh = 0, aiMedium = 0
    for (const c of checks) {
      total += 1
      if (c.status === 'in_progress') inProgress += 1
      else if (c.status === 'completed') completed += 1
      else if (c.status === 'error') errored += 1
      else if (c.status === 'cancelled') cancelled += 1
      totalRefs += c.total_refs || 0
      errorsRefs += refsWithErrors(c)
      warningsRefs += refsWithWarnings(c)
      hallucRefs += c.hallucination_count || 0
      unverifiedRefs += c.unverified_count || 0
      // Only a finished check can say what is verified: in a running or stopped
      // one, "no issue recorded" also covers references nobody has checked yet.
      verifiedRefs += c.refs_verified ?? (c.status === 'completed'
        ? Math.max(0, (c.total_refs || 0) - (c.errors_count || 0) - (c.warnings_count || 0) - (c.unverified_count || 0) - (c.hallucination_count || 0))
        : 0)
      if (c.ai_detection_band === 'high') aiHigh += 1
      else if (c.ai_detection_band === 'medium') aiMedium += 1
    }
    return { total, completed, inProgress, errored, cancelled, totalRefs, errorsRefs, warningsRefs, hallucRefs, unverifiedRefs, verifiedRefs, aiHigh, aiMedium }
  }, [checks])

  // Fetch aggregated LLM usage. Re-runs whenever the batch's progress
  // changes (so the budget chip ticks up while papers complete).
  const fetchUsage = useCallback(async () => {
    if (!batchId) return
    try {
      const resp = await api.getBatchLLMUsage(batchId)
      setUsage(resp.data || {})
    } catch (e) {
      logger.warn('BatchSummary', 'fetchUsage failed', e)
    }
  }, [batchId])

  useEffect(() => {
    fetchUsage()
  }, [fetchUsage, agg.completed, agg.errored, agg.cancelled])

  // R26: sync the locally-tracked shared team from the batch summary. The
  // summary's team_id is null for an unshared batch.
  useEffect(() => {
    setSharedTeamId(selectedBatch?.team_id ?? null)
  }, [selectedBatch?.team_id, batchId])

  // R26: load the teams the user can share with. Soft-fails (and stays empty)
  // in single-user mode where /api/teams returns nothing actionable.
  useEffect(() => {
    let cancelled = false
    ;(async () => {
      try {
        const resp = await api.getTeams()
        if (!cancelled) setMyTeams(resp.data?.teams || [])
      } catch {
        if (!cancelled) setMyTeams([])
      }
    })()
    return () => { cancelled = true }
  }, [batchId])

  const handleShareWithTeam = useCallback(async (teamIdRaw) => {
    if (!batchId) return
    const teamId = Number(teamIdRaw) || 0 // 0 == unshare
    setShareBusy(true)
    setProblem(null)
    try {
      await api.shareBatchWithTeam(batchId, teamId)
      setSharedTeamId(teamId || null)
      // Refresh so the summary + child rows reflect the new team_id.
      await selectBatch(batchId)
    } catch (e) {
      setProblem(`Sharing was not changed. ${errorText(e)}`)
    } finally {
      setShareBusy(false)
    }
  }, [batchId, selectBatch])

  // v0.7.57: fan out a `refchecker:check-completed` window event
  // when a poll detects new completions. The 16-WS cap (v0.7.44)
  // means only a handful of children dispatch this themselves; for
  // 800-paper batches the SeenReferencesView library tab would never
  // refresh because 784 child completions were invisible. Now the
  // poll fires the event whenever agg.completed climbs, so the
  // library refreshes through the existing listener (no extra wiring).
  const prevCompletedRef = useRef(0)
  useEffect(() => {
    if (agg.completed > prevCompletedRef.current) {
      try {
        window.dispatchEvent(new CustomEvent('refchecker:check-completed', {
          detail: { batchId, completed: agg.completed, total: agg.total },
        }))
      } catch { /* SSR guard */ }
    }
    prevCompletedRef.current = agg.completed
  }, [agg.completed, agg.total, batchId])

  // Live refresh while any child is in_progress. Polls the batch
  // detail every 4s. WebSocket multiplex (v0.7.44 capped at 16) means
  // we can't rely on per-child WS for every paper in a 800-strong
  // batch — periodic re-fetch is the catch-all.
  useEffect(() => {
    if (!batchId || agg.inProgress === 0) return
    const id = setInterval(() => {
      selectBatch(batchId)
    }, 4000)
    return () => clearInterval(id)
  }, [batchId, agg.inProgress, selectBatch])

  const handleCancelAll = async () => {
    if (!batchId || isCancelling) return
    const ok = await confirm({
      title: `Stop ${agg.inProgress} ${agg.inProgress === 1 ? 'paper' : 'papers'} in progress?`,
      description: 'Completed checks are kept.',
      actionLabel: 'Stop papers',
      destructive: true,
    })
    if (!ok) return
    setIsCancelling(true)
    try {
      await api.cancelBatch(batchId)
      await selectBatch(batchId)
    } catch (e) {
      setProblem(`The papers are still running. ${errorText(e)}`)
    } finally {
      setIsCancelling(false)
    }
  }

  // v0.7.47: Cancel + delete in one stroke. The user asked for this so
  // they don't have to do "cancel, wait, confirm delete, wait" when
  // they realise they grabbed the wrong folder.
  const handleCancelAndDelete = async () => {
    if (!batchId || isCancelling) return
    const ok = await confirm({
      title: `Delete all ${agg.total} ${agg.total === 1 ? 'paper' : 'papers'} in this batch?`,
      description: `${agg.inProgress > 0 ? `${agg.inProgress} still in progress will be stopped. ` : ''}Their results are deleted too. This can't be undone.`,
      actionLabel: 'Delete papers',
      destructive: true,
    })
    if (!ok) return
    setIsCancelling(true)
    try {
      await useHistoryStore.getState().deleteBatch(batchId)
    } catch (e) {
      setProblem(`This batch was not deleted. ${errorText(e)}`)
    } finally {
      setIsCancelling(false)
    }
  }

  const filteredChecks = useMemo(() => {
    if (filter === 'all') return checks
    return checks.filter(c => {
      if (filter === 'in_progress') return c.status === 'in_progress'
      if (filter === 'completed') return c.status === 'completed'
      if (filter === 'error') return refsWithErrors(c) > 0 || c.status === 'error'
      if (filter === 'warning') return refsWithWarnings(c) > 0
      if (filter === 'unverified') return (c.unverified_count || 0) > 0
      if (filter === 'hallucinated') return (c.hallucination_count || 0) > 0
      if (filter === 'ai_flagged') return c.ai_detection_band === 'high' || c.ai_detection_band === 'medium'
      return true
    })
  }, [checks, filter])

  if (isLoadingBatch && !selectedBatch) {
    return (
      <div className="rc-card p-4 flex items-center gap-2" role="status" style={{ color: 'var(--color-text-secondary)' }}>
        <Spinner /> Loading batch
      </div>
    )
  }
  // Error/timeout escape hatch — previously this returned null, leaving the
  // user on an indefinite "Loading batch…" (if the request hung) or a blank
  // panel (if it failed). Now a failed/timed-out load is recoverable.
  if (!selectedBatch && batchError) {
    return (
      <Notice
        tone="error"
        title="Couldn’t load this batch"
        action={(
          <button type="button" onClick={() => selectedBatchId && selectBatch(selectedBatchId)} className="rc-btn rc-btn-outline rc-control">
            Retry
          </button>
        )}
      >
        {batchError}
      </Notice>
    )
  }
  if (!selectedBatch) return null

  return (
    <div className="space-y-3">
      {/* Header card */}
      {confirmDialog}
      <section className="rc-card p-4" aria-label="Batch">
        <div className="flex items-start gap-2 flex-wrap">
          <div className="flex-1 min-w-0">
            <h2 className="rc-paper-title">
              {selectedBatch.batch_label || `Batch of ${agg.total} ${agg.total === 1 ? 'paper' : 'papers'}`}
            </h2>
            <div className="text-[13px] mt-1 tabular-nums" style={{ color: 'var(--color-text-secondary)' }}>
              {agg.completed}/{agg.total} completed
              {agg.inProgress > 0 && <span> · {agg.inProgress} in progress</span>}
              {agg.errored > 0 && <span style={{ color: RUN_STATUS.error.color }}> · {agg.errored} failed</span>}
              {agg.cancelled > 0 && <span style={{ color: RUN_STATUS.cancelled.color }}> · {agg.cancelled} cancelled</span>}
            </div>
          </div>
          {/* Realtime presence — team members viewing this same batch (#67) */}
          {batchId && <PresenceAvatars roomId={`batch-${batchId}`} />}
          {/* R26: share the whole batch with a team so its members can open it
              live. Hidden unless the user belongs to at least one team. */}
          {myTeams.length > 0 && (
            <label className="inline-flex items-center gap-1.5 text-xs" style={{ color: 'var(--color-text-secondary)' }} title="Share this batch with a team — members can open it and collaborate live">
              <Icon name="users" size={14} />
              <select
                value={sharedTeamId ?? ''}
                onChange={(e) => handleShareWithTeam(e.target.value)}
                disabled={shareBusy}
                className="rc-select rc-select-sm"
                aria-label="Share batch with team"
              >
                <option value="">Not shared</option>
                {myTeams.map((t) => (
                  <option key={t.id} value={t.id}>{t.name}</option>
                ))}
              </select>
            </label>
          )}
          {agg.completed > 0 && (
            <button
              onClick={() => setShowShare(true)}
              className="rc-btn rc-btn-primary rc-control"
              type="button"
              title="Export one report for this batch — overview plus each paper (HTML, PDF, Markdown or Word)"
            >
              <Icon name="share" size={14} />
              Share batch
            </button>
          )}
          {agg.inProgress > 0 && (
            <button
              onClick={handleCancelAll}
              disabled={isCancelling}
              className="rc-btn rc-btn-danger rc-control"
              type="button"
              title="Stop the in-progress papers. Completed checks stay."
            >
              {isCancelling ? 'Cancelling…' : `Cancel all (${agg.inProgress})`}
            </button>
          )}
          <button
            onClick={handleCancelAndDelete}
            disabled={isCancelling}
            className="rc-btn rc-btn-danger rc-control"
            type="button"
            title={agg.inProgress > 0
              ? 'Cancel any in-progress AND delete every paper in this batch from history.'
              : 'Delete every paper in this batch from history.'}
          >
            {isCancelling ? 'Working' : (agg.inProgress > 0 ? 'Cancel & delete all' : 'Delete all')}
          </button>
        </div>

        {/* Totals across the batch. Each one also filters the list below. */}
        <div className="rc-verdicts mt-4" role="group" aria-label="Filter papers">
          <Chip status="verified" label="Verified" value={agg.verifiedRefs} active={filter === 'completed'}
            onClick={() => setFilter(f => f === 'completed' ? 'all' : 'completed')}
            title="Verified references in finished checks. Shows completed papers." />
          <Chip status="error" label="Errors" value={agg.errorsRefs} active={filter === 'error'}
            onClick={() => setFilter(f => f === 'error' ? 'all' : 'error')}
            title="Show papers with errors, and papers whose check failed" />
          <Chip status="warning" label="Warnings" value={agg.warningsRefs} active={filter === 'warning'}
            onClick={() => setFilter(f => f === 'warning' ? 'all' : 'warning')}
            title="Show papers with warnings" />
          <Chip status="unverified" label="Unverified" value={agg.unverifiedRefs} active={filter === 'unverified'}
            onClick={() => setFilter(f => f === 'unverified' ? 'all' : 'unverified')}
            title="Show papers with references that no source could confirm" />
          <Chip status="hallucination" label="Likely hallucinated" value={agg.hallucRefs} active={filter === 'hallucinated'}
            onClick={() => setFilter(f => f === 'hallucinated' ? 'all' : 'hallucinated')}
            title="Show papers with likely hallucinated references" />
          {(agg.aiHigh + agg.aiMedium) > 0 && (
            <Chip label="AI-flagged papers" value={agg.aiHigh + agg.aiMedium} active={filter === 'ai_flagged'}
              onClick={() => setFilter(f => f === 'ai_flagged' ? 'all' : 'ai_flagged')}
              title="Show papers whose text scored a medium or high AI-likelihood. Advisory only, not proof of AI authorship." />
          )}
          <span className="rc-verdict-total">in {agg.totalRefs} references</span>
        </div>

        <p className="rc-hint mt-3 tabular-nums flex flex-wrap gap-x-3" title="LLM cost by step: extract = bibliography parsing; verify = per-reference lookup; hallucination = references flagged by the pre-screen; suggest = Similar Papers and Suggest alternative; reverify = Apply fix re-runs.">
          <span>LLM {formatTokens((usage.input_tokens || 0) + (usage.output_tokens || 0))} tokens</span>
          <span>{usage.calls || 0} {usage.calls === 1 ? 'call' : 'calls'}</span>
          {(usage.calls || 0) > 0 && <span>{formatCostLabel(usage.cost_usd)}</span>}
          {Object.entries(usage.by_flow || {}).slice(0, 6).map(([flow, sub]) => (
            <span key={flow}>{flow}: {formatCost(sub.cost_usd)}</span>
          ))}
        </p>
      </section>

      {problem && <Notice tone="error" onDismiss={() => setProblem(null)}>{problem}</Notice>}

      {/* Papers list */}
      <section className="rc-card overflow-hidden" aria-label="Papers">
        <div
          className="px-4 py-2 text-[13px] flex items-center justify-between border-b"
        >
          <span>
            Showing {filteredChecks.length} of {checks.length} paper{checks.length === 1 ? '' : 's'}
            {filter !== 'all' && <span> · filter: {filter.replace('_', ' ')}</span>}
          </span>
          {filter !== 'all' && (
            <button
              onClick={() => setFilter('all')}
              type="button"
              className="rc-text-btn"
            >
              Clear filter
            </button>
          )}
        </div>
        <div style={{ maxHeight: '60vh', overflowY: 'auto' }}>
          {filteredChecks.map(c => {
            const issues = [
              ['error', refsWithErrors(c), `with ${plural(refsWithErrors(c), 'an error', 'errors')}`],
              ['warning', refsWithWarnings(c), `with ${plural(refsWithWarnings(c), 'a warning', 'warnings')}`],
              ['unverified', c.unverified_count, 'unverified'],
              ['hallucination', c.hallucination_count, 'likely hallucinated'],
            ].filter(([, n]) => (n || 0) > 0)
            const noIssues = c.status === 'completed' && (c.total_refs || 0) > 0 && issues.length === 0
            const run = RUN_STATUS[c.status] || { label: c.status || 'Unknown', color: 'var(--color-text-muted)' }
            const checkCost = usage.per_check?.[c.id]?.cost_usd
            return (
              <div
                key={c.id}
                className="px-4 py-2 flex items-center gap-3 border-b last:border-b-0"
                style={{ borderColor: 'var(--color-border)' }}
              >
                {/* Title */}
                <div className="flex-1 min-w-0">
                  <div
                    className="text-[13px] font-medium truncate"
                    style={{ color: 'var(--color-text-primary)' }}
                    title={c.custom_label || c.paper_title || c.paper_source}
                  >
                    {c.custom_label || c.paper_title || c.paper_source || `Check #${c.id}`}
                  </div>
                  <div className="text-xs mt-0.5 flex flex-wrap gap-2" style={{ color: 'var(--color-text-secondary)' }}>
                    {c.status !== 'completed' && (
                      <span className="inline-flex items-center gap-1" style={{ color: run.color }}>
                        {c.status === 'in_progress' && <Spinner size={12} />}{run.label}
                      </span>
                    )}
                    {(c.total_refs || 0) > 0 && <span>{c.total_refs} ref{c.total_refs === 1 ? '' : 's'}</span>}
                    {issues.map(([id, n, word]) => (
                      <span key={id} className="inline-flex items-center gap-1">
                        <StatusMark status={id} size={12} decorative />{n} {word}
                      </span>
                    ))}
                    {(c.ai_detection_band === 'high' || c.ai_detection_band === 'medium') && (
                      <span
                        title="AI-generated-text likelihood (advisory, not proof)">
                        AI likelihood: {c.ai_detection_band}
                      </span>
                    )}
                    {noIssues && <span>No issues found</span>}
                    {checkCost === null || checkCost > 0 ? <span>{formatCostLabel(checkCost)}</span> : null}
                  </div>
                </div>
                {/* External view + Open buttons (v0.7.57). The
                    external link only appears when paper_source is an
                    http(s) URL — for file/text uploads there's nothing
                    to point at. */}
                {typeof c.paper_source === 'string' && /^https?:\/\//.test(c.paper_source) && (
                  <button
                    onClick={() => openExternal(c.paper_source)}
                    className="rc-btn rc-btn-outline rc-control flex-shrink-0"
                    title={`Open source URL in browser: ${c.paper_source}`}
                  >
                    Source <Icon name="external" size={12} />
                  </button>
                )}
                <button
                  onClick={() => openBatchChild(c.id)}
                  className="rc-btn rc-btn-outline rc-control flex-shrink-0"
                  disabled={c.status === 'in_progress' && (c.total_refs || 0) === 0}
                  title="Open this paper's standard check view (back navigation preserved)"
                >
                  Open
                </button>
              </div>
            )
          })}
          {filteredChecks.length === 0 && (
            <div className="p-6 text-center text-sm" style={{ color: 'var(--color-text-secondary)' }}>
              No papers match this filter.
            </div>
          )}
        </div>
      </section>
      {showShare && (
        <ShareModal
          batchId={batchId}
          title={selectedBatch.batch_label || `Batch of ${agg.total} ${agg.total === 1 ? 'paper' : 'papers'}`}
          onClose={() => setShowShare(false)}
        />
      )}
    </div>
  )
}
