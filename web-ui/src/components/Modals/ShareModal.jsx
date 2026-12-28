import { useEffect, useMemo, useState } from 'react'
import { exportCheckFile, exportBatchFile, publishCheck } from '../../utils/api'
import ShareAnimationCanvas from './ShareAnimationCanvas'
import { useCheckStore } from '../../stores/useCheckStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useStyleStore } from '../../stores/useStyleStore'
import { buildReferenceSummary } from '../../utils/referenceStatus'
import { applyStyleToReference } from '../../utils/styleIssues'
import { fileErrorText, errorText } from '../../utils/errorText'
import useCopy from '../../hooks/useCopy'
import { useConfirm } from '../common/useConfirm'
import { downloadBlob } from '../../utils/download'
import GlassDialog from '../common/GlassDialog'
import Icon from '../common/Icon'
import Notice from '../common/Notice'
import SegmentedControl from '../common/SegmentedControl'

const safeName = (t) => (t || 'refchecker-report').replace(/[^A-Za-z0-9._-]+/g, '-').slice(0, 80).replace(/^-+|-+$/g, '') || 'refchecker-report'

const FORMATS = [
  { id: 'html', label: 'HTML', ext: 'html', hint: 'Self-contained webpage' },
  { id: 'pdf', label: 'PDF', ext: 'pdf', hint: 'Print-ready document' },
  { id: 'md', label: 'Markdown', ext: 'md', hint: 'LLM-ingestible text' },
  { id: 'docx', label: 'Word', ext: 'docx', hint: 'Editable .docx' },
]

/**
 * "Share this document" — multi-format export (HTML / PDF / Markdown / DOCX)
 * with include/exclude section checkboxes and an optional "suggested
 * corrections" pass, plus opt-in publish-to-web (GitHub Gist → htmlpreview).
 * GPTZero-style: minor year warnings are downweighted server-side, errors and
 * hallucinations elevated. Every option maps to real report content.
 */
export default function ShareModal({ checkId, batchId, title, onClose }) {
  const isBatch = !!batchId
  const checkStore = useCheckStore()
  const selectedCheck = useHistoryStore((s) => s.selectedCheck)
  const [busy, setBusy] = useState(null) // 'download' | 'publish'
  const [fmt, setFmt] = useState('html')
  const [corrections, setCorrections] = useState(false)
  const [publishOpen, setPublishOpen] = useState(false)
  const [token, setToken] = useState(() => localStorage.getItem('refchecker.githubToken') || '')
  const [isPublic, setIsPublic] = useState(false)
  const [shareUrl, setShareUrl] = useState('')
  const [error, setError] = useState('')
  const { copy, label: copyLabel } = useCopy()
  const [confirm, confirmDialog] = useConfirm()

  // Walkthrough animation control. R23: the canvas now PLAYS ONCE and FREEZES
  // on its final frame, so it must STAY MOUNTED —
  // we no longer unmount it after a timer (that blanked the top of the banner).
  // `animKey` forces a fresh canvas mount so the animation re-triggers from
  // frame zero every time the modal opens; ShareModal is conditionally rendered
  // by its parent, so it mounts fresh on every open and `animKey` bumps once
  // per open (close+reopen replays once, then holds). No record/download button:
  // it's a live, self-contained preview.
  const [animKey, setAnimKey] = useState(0)
  useEffect(() => {
    // Mount-only: fires exactly once per open.
    setAnimKey((k) => k + 1)
  }, [])

  // Best-effort summary for the included-scans state + the build animation.
  // The animation's reference / warning / error counts MUST equal the numbers
  // the app's Summary bar shows, so they are derived from the very same source
  // of truth (buildReferenceSummary → getEffectiveReferenceStatus), not a
  // separate, looser recompute. `errors` groups errors + hallucinations so the
  // gauge/chips line up with the "problem" references the user sees — identical
  // to the in-app walkthrough (StatsSection).
  //
  // R48: the canonical summary is STYLE-AWARE (matching StatsSection/HealthBadge):
  // the active citation style can suppress style-conforming warnings, which moves
  // the verified/warning boundary. We apply the style as StatsSection does,
  // so the summary passed to the export is identical to the report card the
  // user is looking at — that is what removes the export's verified/warning
  // off-by-one (30/8/82% badge vs 29/9/80% export).
  const styleFormat = useStyleStore((s) => s.format)
  const summary = useMemo(() => {
    const rawRefs = selectedCheck?.references || selectedCheck?.results || checkStore.references || []
    // The live store may hold another check than the one being shared.
    const isLive = !selectedCheck || selectedCheck.id === undefined || selectedCheck.id === checkStore.currentCheckId
    const ai = selectedCheck?.ai_detection || (isLive ? checkStore.aiDetection : null) || null
    // The share dialog only opens on a finished check, so treat it as complete
    // (respect an explicit status if one is present on the selected check).
    const rawStatus = (selectedCheck?.status || '').toLowerCase()
    const isComplete = rawStatus ? !['in_progress', 'pending', 'checking', 'queued', 'processing', 'started'].includes(rawStatus) : true
    // Style-filter each ref's issues exactly as StatsSection does before counting.
    const refs = (Array.isArray(rawRefs) ? rawRefs : []).map((r) => applyStyleToReference(r, styleFormat))
    // Pull whatever aggregate stats the surface already has so progress totals
    // are honoured; reference buckets are recomputed from the refs themselves.
    const aggregate = selectedCheck || checkStore.stats || {}
    const s = buildReferenceSummary({ stats: aggregate, references: refs, isComplete })
    const stats = {
      // All of them, with those that have no result named as such.
      total: s.totalRefs,
      verified: s.references.verified,
      warnings: s.references.warnings,
      // Mirror the StatsSection results bar EXACTLY: its "errors" chip is
      // references.errors only — hallucinated refs are a SEPARATE bucket, NOT
      // folded into errors. Grouping them here made the share card read 9
      // errors while the bar showed 7 (the user-reported "video doesn't match
      // the results"). The share video must equal what the bar displays.
      errors: s.references.errors,
      unverified: s.references.unverified,
      hallucinated: s.references.hallucinated,
      withoutResult: Math.max(s.references.withoutResult, s.totalRefs - s.processedRefs),
    }
    const aiOn = isBatch || (!!ai && ai.band !== 'unavailable' && ai.band !== 'inconclusive')
    // `canonical` is the full style-aware buildReferenceSummary result handed to
    // the export so the file shows the SAME counts + citation-health % the user
    // sees in the badge / report card.
    return { refs, ai, stats, aiOn, canonical: s }
  }, [selectedCheck, checkStore.references, checkStore.aiDetection, checkStore.stats, checkStore.currentCheckId, isBatch, styleFormat])

  // Section include/exclude checkboxes (the export "what to include" controls).
  const [sections, setSections] = useState({ summary: true, ai: true, issues: true, references: true })
  const toggleSection = (k) => setSections((s) => ({ ...s, [k]: !s[k] }))
  const includeList = Object.entries(sections).filter(([k, v]) => v && (k !== 'ai' || summary.aiOn)).map(([k]) => k)
  // The server reads an empty choice as "everything", so nothing may be sent then.
  const nothingChosen = includeList.length === 0

  const SECTION_DEFS = [
    { id: 'summary', label: 'Summary & verdict', always: false },
    { id: 'ai', label: 'AI-text detection', disabled: !summary.aiOn },
    { id: 'issues', label: 'Issues to address', always: false },
    { id: 'references', label: 'Full reference list', always: false },
  ]

  // The findings the app is showing per reference after the style / cosmetic
  // filter above, in stored-result order. The export keeps only these stored
  // findings, so the report's issue LIST matches the app, not just its counts
  // — otherwise a suppressed false positive re-surfaces only in the file. Only
  // the identifying type + text of each finding is sent; the server renders its
  // own stored copy.
  const filteredRefs = () => {
    const slim = (issues) => (Array.isArray(issues) ? issues : []).map((issue) => ({
      error_type: issue?.error_type || issue?.warning_type || '',
      error_details: issue?.error_details || issue?.warning_details || '',
    }))
    return (summary.refs || []).map((r) => ({ errors: slim(r?.errors), warnings: slim(r?.warnings) }))
  }

  const handleDownload = async () => {
    setBusy('download'); setError('')
    try {
      const opts = { fmt, corrections, include: includeList.length ? includeList : undefined }
      // R48: hand the FE's canonical (style-aware) summary to the single-check
      // export so its counts + citation-health match the badge / report card.
      // Batch exports aggregate many checks server-side, so they keep the
      // server computation.
      const res = await (isBatch
        ? exportBatchFile(batchId, opts)
        : exportCheckFile(checkId, { ...opts, summary: summary.canonical, filteredRefs: filteredRefs() }))
      const ext = FORMATS.find((f) => f.id === fmt)?.ext || 'html'
      downloadBlob(res.data, `${safeName(title || (isBatch ? 'batch-report' : 'report'))}.${ext}`)
    } catch (e) {
      setError(`The report could not be made. ${await fileErrorText(e)}`)
    } finally { setBusy(null) }
  }

  const [shareNote, setShareNote] = useState('')

  // The publish paths take the SAME report options as the download, so a
  // published link matches what the dialog was configured to produce. Without
  // this, unchecking a section had no effect on a shared link.
  const reportOpts = () => ({
    include: includeList.length ? includeList.join(',') : undefined,
    corrections,
    summary: summary.canonical,
    filteredRefs: filteredRefs(),
  })

  const handlePublish = async () => {
    setBusy('publish'); setError(''); setShareUrl(''); setShareNote('')
    try {
      localStorage.setItem('refchecker.githubToken', token)
      const res = await publishCheck(checkId, { adapter: 'github_gist', token, public: isPublic, ...reportOpts() })
      setShareUrl(res.data?.url || '')
    } catch (e) {
      setError(`The report was not published. ${errorText(e)}`)
    } finally { setBusy(null) }
  }

  // Quick link: zero-config anonymous host — no domain, no token.
  const handleQuickLink = async () => {
    const ok = await confirm({
      title: 'Upload this report to a public host?',
      description: 'The report goes to tmpfiles.org as a PDF. Anyone who has the link can open it, and it cannot be taken back from here. The host deletes it after a while.',
      actionLabel: 'Upload and get link',
    })
    if (!ok) return
    setBusy('quicklink'); setError(''); setShareUrl(''); setShareNote('')
    try {
      const res = await publishCheck(checkId, { adapter: 'quick_link', ...reportOpts() })
      setShareUrl(res.data?.url || '')
      setShareNote('PDF report on tmpfiles.org. Anyone with this link can open it until the host deletes it.')
    } catch (e) {
      setError(`No link was made. ${errorText(e)}`)
    } finally { setBusy(null) }
  }

  return (
    <GlassDialog
      open
      onOpenChange={(next) => { if (!next) onClose() }}
      closeOnBackdropClick
      title={isBatch ? 'Share this batch' : 'Share this document'}
      description={isBatch
        ? 'Export one report: an overview of every paper, then each paper in detail.'
        : 'Export a self-contained report, or publish a link anyone can view.'}
      footer={<button type="button" onClick={onClose} className="rc-btn rc-btn-form rc-btn-secondary rc-control">Done</button>}
    >
        {confirmDialog}
        <div className="space-y-5">
          {/* Walkthrough video — the animated summary for THIS check, shown in
              the download banner (auto-generated per check, reflects its real
              per-article numbers — identical to the Summary bar). No record /
              download button: it's a live preview. R23: plays ONCE and then
              FREEZES on its final frame, and STAYS MOUNTED so the top never
              blanks. `animKey` remounts the canvas on each open so the
              animation restarts from frame zero (close+reopen replays once,
              then holds). */}
          {!isBatch && summary.stats.total > 0 && (
            <ShareAnimationCanvas
              key={animKey}
              title={title}
              stats={summary.stats}
              aiBand={summary.ai?.band}
              aiScore={summary.ai?.overall_score}
              height={200}
            />
          )}

          {/* Format selector */}
          <div>
            <div className="text-xs font-medium mb-2" style={{ color: 'var(--color-text-secondary)' }}>Format</div>
            <SegmentedControl
              fill
              aria-label="Format"
              value={fmt}
              onValueChange={setFmt}
              items={FORMATS.map((f) => ({ value: f.id, label: f.label, title: f.hint }))}
            />
          </div>

          {/* Section include/exclude */}
          <div>
            <div className="text-xs font-medium mb-2" style={{ color: 'var(--color-text-secondary)' }}>Include sections</div>
            <div className="grid grid-cols-2 gap-x-4 gap-y-1.5">
              {SECTION_DEFS.map((s) => (
                <label key={s.id} className="flex items-center gap-2 text-[13px]"
                  style={{ color: s.disabled ? 'var(--color-text-muted)' : 'var(--color-text-primary)', opacity: s.disabled ? 0.5 : 1 }}>
                  <input type="checkbox" disabled={s.disabled}
                    checked={!s.disabled && sections[s.id]}
                    onChange={() => toggleSection(s.id)} />
                  {s.label}
                  {s.id === 'ai' && !summary.aiOn && <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>(none)</span>}
                </label>
              ))}
            </div>
            <label className="flex items-center gap-2 text-[13px] mt-2.5 pt-2.5" style={{ color: 'var(--color-text-primary)', borderTop: '1px solid var(--color-border)' }}>
              <input type="checkbox" checked={corrections} onChange={(e) => setCorrections(e.target.checked)} />
              Include suggested corrections
              <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>(verified-source fixes)</span>
            </label>
          </div>

          {busy === 'download' && (
            <div className="text-xs text-center" style={{ color: 'var(--color-text-muted)' }}>
              Building your {FORMATS.find((f) => f.id === fmt)?.label} report…
            </div>
          )}

          {nothingChosen && <p role="status" className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>Choose at least one section to put in the report.</p>}

          {/* Export actions */}
          <div className="flex gap-2 flex-wrap">
            <button type="button" onClick={handleDownload} disabled={!!busy || nothingChosen}
              className="rc-btn rc-btn-form rc-btn-primary rc-control">
              <Icon name="download" size={14} />
              {busy === 'download' ? 'Preparing…' : `Download ${FORMATS.find((f) => f.id === fmt)?.label}`}
            </button>
            {!isBatch && (
              <button type="button" onClick={handleQuickLink} disabled={!!busy || nothingChosen}
                className="rc-btn rc-btn-form rc-btn-outline rc-control"
                title="Upload the PDF report to a public host and get a link. No account needed">
                <Icon name="external" size={14} />
                {busy === 'quicklink' ? 'Creating link…' : 'Quick link'}
              </button>
            )}
            {!isBatch && (
              <button type="button" onClick={() => setPublishOpen((v) => !v)} aria-expanded={publishOpen}
                className="rc-btn rc-btn-form rc-btn-outline rc-control">
                <Icon name="upload" size={14} />
                Publish to GitHub
              </button>
            )}
          </div>

          {/* Publish panel */}
          {!isBatch && publishOpen && (
            <div className="rc-card p-3 space-y-2">
              <div className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
                Puts the HTML report in a GitHub Gist and gives a link to it. Needs a personal access token with <code>gist</code> scope. The token is kept in this browser and sent only to publish.
              </div>
              <input
                type="password"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                aria-label="GitHub token"
                placeholder="GitHub token (gist scope)"
                className="rc-input"
              />
              <label className="flex items-center gap-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                <input type="checkbox" checked={isPublic} onChange={(e) => setIsPublic(e.target.checked)} />
                Public gist, which anyone can find. If off, only people with the link can open it
              </label>
              <button type="button" onClick={handlePublish} disabled={!token.trim() || !!busy || nothingChosen}
                className="rc-btn rc-btn-form rc-btn-primary rc-control">
                {busy === 'publish' ? 'Publishing…' : 'Publish & get link'}
              </button>
            </div>
          )}

          {/* Share URL */}
          {shareNote && <div className="text-xs" style={{ color: 'var(--color-text-muted)' }}>{shareNote}</div>}
          {shareUrl && (
            <div className="flex items-center gap-2">
              <input readOnly aria-label="Share link" value={shareUrl}
                className="rc-input flex-1" />
              <button type="button" onClick={() => copy(shareUrl)} className="rc-btn rc-btn-form rc-btn-outline rc-control">
                {copyLabel('Copy')}
              </button>
            </div>
          )}

          {error && <Notice tone="error">{error}</Notice>}
        </div>
    </GlassDialog>
  )
}
