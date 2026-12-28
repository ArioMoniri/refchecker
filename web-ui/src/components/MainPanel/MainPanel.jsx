import { useEffect, useRef, useState, useCallback, useMemo } from 'react'
import InputSection from './InputSection'
import StatusSection from './StatusSection'
import StatsSection from './StatsSection'
import ReferenceList from './ReferenceList'
import CorrectionsView from './CorrectionsView'
import OnboardingBanner from './OnboardingBanner'
import FieldGuide from './FieldGuide'
import GlobalDropZone from './GlobalDropZone'
import AIDetectionPanel from './AIDetectionPanel'
import WatermarkPanel from './WatermarkPanel'
import HealthBadge from './HealthBadge'
import RetractionCheck from './RetractionCheck'
import GapFinder from './GapFinder'
import CitationIntegrity from './CitationIntegrity'
import ArticleAssistant from './ArticleAssistant'
import ActionPanelGrid from './ActionPanelGrid'
import LLMUsageBadge from './LLMUsageBadge'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { useCheckStore } from '../../stores/useCheckStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useStyleStore } from '../../stores/useStyleStore'
import { useShallow } from 'zustand/react/shallow'
import { applyStatusFilter, computeReferenceStats, correctionTags } from '../../utils/referenceStatus'
import { applyStyleToReference } from '../../utils/styleIssues'
import { CITATION_STYLES, listCustomCitationStyles } from '../../utils/formatters'
import { openPaper } from '../../stores/useInputRequestStore'
import { useViewStore } from '../../stores/useViewStore'
import CitationCheckLauncher from '../CitationCheck/CitationCheckLauncher'
import GlassBar from '../common/GlassBar'
import GlassSurface from '../common/GlassSurface'
import SegmentedControl from '../common/SegmentedControl'
import Icon from '../common/Icon'
import Notice from '../common/Notice'
import lazyPanel from '../common/lazyPanel'
import { scrollBehavior } from '../../utils/motion'

const SeenReferencesView = lazyPanel(() => import('./SeenReferencesView'))
const BatchSummaryView = lazyPanel(() => import('./BatchSummaryView'))
const GraphView = lazyPanel(() => import('./GraphView'))
const SimilarPapersPanel = lazyPanel(() => import('./SimilarPapersPanel'))
const ExploreGraphView = lazyPanel(() => import('./ExploreGraphView'), { overlay: true })

/** Citation style for every tab: it decides which style-only differences count as issues. */
function CitationStylePicker() {
  const format = useStyleStore(s => s.format)
  const setFormat = useStyleStore(s => s.setFormat)
  const customs = listCustomCitationStyles()
  return (
    <select
      value={format}
      onChange={(e) => setFormat(e.target.value, { userSelected: true })}
      className="rc-select rc-select-sm min-w-0"
      style={{ maxWidth: 172 }}
      aria-label="Citation style"
      title="Citation style used to show references and suggestions. Differences the style allows are not counted as issues."
    >
      {CITATION_STYLES.map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
      {customs.length > 0 && (
        <optgroup label="Custom">
          {customs.map(s => <option key={s.id} value={`custom:${s.id}`}>{s.label || s.id}</option>)}
        </optgroup>
      )}
    </select>
  )
}

/**
 * Main panel containing input, status, stats, and references
 * All checks are treated as peers - no special handling for "current" vs "history"
 */
export default function MainPanel({ banner = null }) {
  const mainRef = useRef(null)
  const contentRef = useRef(null)
  const [showScrollTop, setShowScrollTop] = useState(false)
  const [resultsTab, setResultsTab] = useState('references') // references | corrections | graph
  // Graph and Similar Papers mount on their first visit and stay mounted after it.
  const [visitedTabs, setVisitedTabs] = useState({ references: true, corrections: true })
  if (!visitedTabs[resultsTab]) setVisitedTabs(prev => ({ ...prev, [resultsTab]: true }))
  const globalView = useViewStore(s => s.view)
  const setGlobalView = useViewStore(s => s.setView)
  const [showExplore, setShowExplore] = useState(false) // ResearchRabbit-style fullscreen Explore graph overlay (#68)

  // When a citation highlight in the document links back to its reference,
  // make sure the References tab is showing so the target card can flash.
  useEffect(() => {
    const onFocus = () => { setGlobalView('check'); setResultsTab('references') }
    window.addEventListener('refchecker:focus-reference', onFocus)
    return () => window.removeEventListener('refchecker:focus-reference', onFocus)
  }, [setGlobalView])

  const {
    status: checkStoreStatus,
    references: checkStoreRefs,
    stats: checkStoreStats,
    aiDetection: checkStoreAiDetection,
    watermark: checkStoreWatermark,
    currentCheckId,
    clearStatusFilter,
    statusFilter,
  } = useCheckStore(useShallow(s => ({
    status: s.status,
    references: s.references,
    stats: s.stats,
    aiDetection: s.aiDetection,
    watermark: s.watermark,
    currentCheckId: s.currentCheckId,
    clearStatusFilter: s.clearStatusFilter,
    statusFilter: s.statusFilter,
  })))
  const { selectedCheck, selectedCheckId, isLoadingDetail, selectedBatchId, backToBatch, detailError, selectCheck } = useHistoryStore()
  // Subscribe so the tab badges re-evaluate the style-aware corrections
  // count whenever the user flips the citation style dropdown.
  const activeStyle = useStyleStore(s => s.format)

  // Track scroll position to show/hide scroll-to-top button
  useEffect(() => {
    const mainElement = mainRef.current
    if (!mainElement) return

    const handleScroll = () => {
      setShowScrollTop(mainElement.scrollTop > 300)
    }

    mainElement.addEventListener('scroll', handleScroll, { passive: true })
    return () => mainElement.removeEventListener('scroll', handleScroll)
  }, [])


  // Scroll to top handler
  const scrollToTop = useCallback(() => {
    mainRef.current?.scrollTo({ top: 0, behavior: scrollBehavior() })
  }, [])

  // Determine what to display:
  // - selectedCheckId === -1: "New refcheck" placeholder -> show input form
  // - selectedCheckId is set: show that check's data from selectedCheck
  // - No selection but check running: show input (shouldn't happen normally)
  const isNewRefcheckSelected = selectedCheckId === -1
  const isViewingCheck = selectedCheckId !== null && selectedCheckId !== -1
  // v0.7.45: batch summary view takes over the main panel when a batch
  // row is selected from the sidebar. Per-paper drill-in keeps the
  // standard check view but adds a "← Back to batch" link at the top.
  const isViewingBatch = selectedBatchId != null && selectedCheckId == null

  // Clear status filter when switching views
  useEffect(() => {
    clearStatusFilter()
  }, [selectedCheckId, clearStatusFilter])

  // Show input when "New refcheck" is selected or there is no check to show
  const showInput = isNewRefcheckSelected || !isViewingCheck
  
  // Show content when viewing any check
  // Without the check itself there is nothing true to say about it.
  // A check running here is known from its live events, and must stay cancellable.
  const isRunningHere = selectedCheckId === currentCheckId && checkStoreStatus === 'checking'
  const couldNotOpen = isViewingCheck && !isRunningHere && detailError?.id === selectedCheckId && !selectedCheck?.results
  const showContent = isViewingCheck && !couldNotOpen

  // Unified data source - all checks treated equally
  // Source from selectedCheck for ANY selected check (current or not)
  // Fall back to checkStore only if selectedCheck isn't loaded yet for current check
  const isCurrentCheck = selectedCheckId === currentCheckId
  const hasSelectedCheckData = selectedCheck && selectedCheck.id === selectedCheckId
  
  // Determine status
  const displayStatus = hasSelectedCheckData 
    ? selectedCheck.status 
    : (isCurrentCheck ? checkStoreStatus : 'idle')
  
  const isInProgress = displayStatus === 'in_progress' || displayStatus === 'checking'
  const isComplete = displayStatus === 'completed' || displayStatus === 'cancelled'
  // Nothing is running any more. A failed run counts: its unfinished references
  // have no result and must not look as if one were still on its way.
  const hasEnded = isComplete || displayStatus === 'error'
  // The reader asked for the text analysis alone, so there is nothing to say about references.
  const aiOnly = displayStatus === 'completed' && (hasSelectedCheckData ? selectedCheck : checkStoreStats)?.extraction_method === 'ai_only'
  // Get paper title and source for export
  const displayPaperTitle = hasSelectedCheckData 
    ? (selectedCheck.custom_label || selectedCheck.paper_title)
    : null
  const displayPaperSource = hasSelectedCheckData 
    ? selectedCheck.paper_source 
    : null
  // Build unified references list FIRST (needed by buildStats)
  // For current check, prefer live checkStore data; for other checks, use selectedCheck
  const displayRefs = useMemo(() => {
    // Current check: use live WebSocket data from checkStore
    if (isCurrentCheck && checkStoreRefs && checkStoreRefs.length > 0) {
      return checkStoreRefs
    }
    
    // Other checks or current check without live data: use selectedCheck
    // `index` is the row's place on screen. The number the server knows the
    // reference by stays in `server_ref_id` (utils/referenceIdentity.js).
    if (hasSelectedCheckData && selectedCheck.results) {
      return selectedCheck.results.map((ref, idx) => ({
        ...ref,
        index: idx
      }))
    }
    
    return []
  }, [isCurrentCheck, checkStoreRefs, hasSelectedCheckData, selectedCheck])

  // Build unified stats
  // For current check, prefer live checkStore stats; for other checks, compute from selectedCheck
  const displayStats = useMemo(() => {
    // Current check: use live WebSocket data from checkStore
    if (isCurrentCheck && checkStoreStats && checkStoreStats.total_refs > 0) {
      return checkStoreStats
    }
    
    if (hasSelectedCheckData) {
      const totalRefs = selectedCheck.total_refs || 0
      // Older servers do not send processed_refs. Only a completed run may then
      // be taken as fully processed; otherwise count what has a result.
      const processedRefs = selectedCheck.processed_refs
        ?? (displayStatus === 'completed' ? totalRefs : (computeReferenceStats(displayRefs, true)?.totalProcessed || 0))
      const errorsCount = selectedCheck.errors_count || 0
      const warningsCount = selectedCheck.warnings_count || 0
      const suggestionsCount = selectedCheck.suggestions_count || 0
      const unverifiedCount = selectedCheck.unverified_count || 0
      const hallucinationCount = selectedCheck.hallucination_count 
        ?? displayRefs?.filter(r => r.status === 'hallucination' || r.hallucination_assessment?.verdict === 'LIKELY').length 
        ?? 0
      
      // Use stored refs_verified if available, otherwise calculate
      const verifiedCount = selectedCheck.refs_verified ?? selectedCheck.verified_count ?? 
        Math.max(0, (isInProgress ? processedRefs : totalRefs) - errorsCount - warningsCount - unverifiedCount)
      
      // Use stored paper-level counts if available, otherwise compute from results
      let refsWithErrors = selectedCheck.refs_with_errors
      let refsWithWarningsOnly = selectedCheck.refs_with_warnings_only
      
      // If not stored, compute from results
      if (refsWithErrors === undefined && displayRefs?.length > 0) {
        refsWithErrors = displayRefs.filter(r => 
          r.errors?.some(e => e.error_type !== 'unverified')
        ).length
      }
      if (refsWithWarningsOnly === undefined && displayRefs?.length > 0) {
        refsWithWarningsOnly = displayRefs.filter(r => 
          r.warnings?.length > 0 && !r.errors?.some(e => e.error_type !== 'unverified')
        ).length
      }
      
      return {
        total_refs: totalRefs,
        processed_refs: processedRefs,
        verified_count: verifiedCount,
        refs_verified: verifiedCount,
        errors_count: errorsCount,
        warnings_count: warningsCount,
        suggestions_count: suggestionsCount,
        unverified_count: unverifiedCount,
        hallucination_count: hallucinationCount,
        refs_with_errors: refsWithErrors ?? 0,
        refs_with_warnings_only: refsWithWarningsOnly ?? 0,
        progress_percent: totalRefs > 0 ? (processedRefs / totalRefs) * 100 : 0,
      }
    }
    
    // Fallback to checkStore 
    if (checkStoreStats) {
      return checkStoreStats
    }
    
    // Default empty stats
    return {
      total_refs: 0,
      processed_refs: 0,
      verified_count: 0,
      refs_verified: 0,
      errors_count: 0,
      warnings_count: 0,
      suggestions_count: 0,
      unverified_count: 0,
      hallucination_count: 0,
      refs_with_errors: 0,
      refs_with_warnings_only: 0,
      progress_percent: 0,
    }
  }, [isCurrentCheck, checkStoreStats, hasSelectedCheckData, selectedCheck, displayRefs, isInProgress, displayStatus])

  // Document-level AI-generated-text detection: live result for the current
  // check, else the persisted result on a selected historical check.
  const displayWatermark = useMemo(() => {
    if (isCurrentCheck && checkStoreWatermark) return checkStoreWatermark
    if (hasSelectedCheckData && selectedCheck.watermark) return selectedCheck.watermark
    return null
  }, [isCurrentCheck, checkStoreWatermark, hasSelectedCheckData, selectedCheck])

  const displayAiDetection = useMemo(() => {
    if (isCurrentCheck && checkStoreAiDetection) return checkStoreAiDetection
    if (hasSelectedCheckData && selectedCheck.ai_detection) return selectedCheck.ai_detection
    return null
  }, [isCurrentCheck, checkStoreAiDetection, hasSelectedCheckData, selectedCheck])

  // Reflect the active Summary filter in the tab counts, not just in the list.
  // The corrections count applies the SAME style filter as the Summary and the
  // Corrections view; otherwise a reference whose only issue is a
  // style-suppressed venue mismatch shows as "Corrections 1" while the view
  // reads "No corrections needed".
  const tabItems = useMemo(() => {
    const refsForCount = applyStatusFilter(
      (displayRefs || []).map(r => applyStyleToReference(r, activeStyle)), statusFilter, hasEnded,
    )
    const correctionsCount = refsForCount.filter(r => correctionTags(r, hasEnded).size > 0).length
    return [
      { value: 'references', label: 'References', count: refsForCount.length },
      { value: 'corrections', label: 'Corrections', count: correctionsCount },
      // The graph always draws the whole bibliography.
      { value: 'graph', label: 'Graph', count: (displayRefs || []).length },
      { value: 'similar', label: 'Similar Papers', count: null },
    ]
  }, [displayRefs, statusFilter, hasEnded, activeStyle])

  return (
    <main
      id="main"
      tabIndex={-1}
      ref={mainRef}
      className="flex-1 relative rc-main"
      style={{ backgroundColor: 'var(--color-bg-primary)', overflowY: 'scroll', outline: 'none' }}
    >
      {/* Window-wide drag/drop overlay — handles both HTML5 drops AND
          Tauri's 'Open With → RefChecker' file-open events. */}
      <GlobalDropZone />
      {banner}

      <div ref={contentRef} className="rc-content">
        {globalView === 'seen' ? (
          <SeenReferencesView />
        ) : isViewingBatch ? (
          <BatchSummaryView />
        ) : (
        <>
        {/* Back-to-batch link — shown when the user drilled into a
            specific paper from a batch summary. v0.7.45. */}
        {selectedBatchId && isViewingCheck && (
          <button
            onClick={backToBatch}
            className="rc-btn rc-btn-outline rc-control self-start"
            type="button"
            title="Return to the batch summary"
          >
            <Icon name="arrow-left" size={14} /> Back to batch
          </button>
        )}
        {/* The input comes first so it is on screen without scrolling; the
            first-launch steps and the field guide follow it. */}
        {showInput && <InputSection />}
        {showInput && (
          <OnboardingBanner
            onOpenSettings={(section) => useSettingsStore.getState().openSettings(section)}
          />
        )}
        {showInput && <FieldGuide />}

        {couldNotOpen && (
          <Notice
            tone="error"
            title="This check could not be opened"
            action={<button type="button" className="rc-btn rc-btn-outline rc-control" onClick={() => selectCheck(selectedCheckId, { force: true })}>Retry</button>}
          >
            {detailError.message}
          </Notice>
        )}

        {/* Status Section */}
        {showContent && (
          <StatusSection />
        )}

        {/* Stats Section — minimal health chip sits in its header row */}
        {showContent && !aiOnly && (
          <StatsSection
            stats={displayStats}
            isComplete={hasEnded}
            runStatus={isInProgress ? 'in_progress' : displayStatus}
            references={displayRefs}
            paperTitle={displayPaperTitle}
            paperSource={displayPaperSource}
            aiBand={displayAiDetection?.band}
            aiScore={displayAiDetection?.overall_score}
            videoKey={`statvid-${selectedCheckId}`}
            healthBadge={<HealthBadge references={displayRefs} />}
            // Shown while the run spends tokens and after it stopped early too.
            usageChip={<LLMUsageBadge checkId={selectedCheckId} isComplete={hasEnded} />}
          />
        )}

        {/* On-demand article tools in a 2×2 button grid — each pill keeps its
            cell and never shifts; clicking one opens its details full-width in
            the shared region directly below the grid (ActionPanelGrid owns the
            accordion). Capped at 760px so the pills don't stretch edge-to-edge. */}
        {showContent && isComplete && (
          <ActionPanelGrid>
            {/*
             * Per-article remount keys (#bug: cross-article result bleed).
             * In a batch, these on-demand panels keep their fetched results
             * in local state. Without a key tied to the selected article,
             * React reuses the same instance when switching articles, so
             * article A's Retraction / Gap-finder / Citation-numbering
             * results leak onto article B. Keying each on `selectedCheckId`
             * forces a fresh mount per article — every article gets its own
             * clean state and never inherits a sibling's results.
             */}
            <RetractionCheck
              key={`ret-${selectedCheckId}`}
              checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
              references={displayRefs}
            />
            <GapFinder
              key={`gap-${selectedCheckId}`}
              checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
              references={displayRefs}
            />
            <CitationIntegrity
              key={`cite-${selectedCheckId}`}
              checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
            />
            <ArticleAssistant
              key={`assist-${selectedCheckId}`}
              checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
            />
          </ActionPanelGrid>
        )}

        {/* Document-level AI-generated-text detection (opt-in) */}
        {showContent && displayAiDetection && (
          <AIDetectionPanel
            key={`ai-${selectedCheckId}`}
            detection={displayAiDetection}
            checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
          />
        )}

        {/* Opt-in watermark / provenance checks */}
        {showContent && displayWatermark && (
          <WatermarkPanel
            key={`wm-${selectedCheckId}`}
            result={displayWatermark}
            checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
          />
        )}

        {showContent && hasEnded && !aiOnly && (
          <CitationCheckLauncher
            key={`cc-${selectedCheckId}`}
            checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
            paperTitle={displayPaperTitle}
            onOpenCorrections={() => setResultsTab('corrections')}
          />
        )}

        {/* References / Corrections tabs */}
        {showContent && (
          <div>
            <GlassBar className="mb-3" role="region" aria-label="Results toolbar">
              <SegmentedControl
                semantics="tabs"
                aria-label="Results view"
                className="min-w-0"
                value={resultsTab}
                onValueChange={setResultsTab}
                items={tabItems}
              />
              <div className="flex items-center gap-2 ml-auto min-w-0">
                {statusFilter?.length > 0 && (
                  <button
                    type="button"
                    onClick={clearStatusFilter}
                    className="rc-btn rc-btn-ghost rc-control"
                    title="Show all references again"
                  >
                    <Icon name="close" size={14} /> Clear filter
                  </button>
                )}
                {isViewingCheck && <CitationStylePicker />}
              </div>
            </GlassBar>
            {/*
             * Tabs are hidden rather than unmounted, so their state survives a
             * tab switch: the Graph's expanded nodes and loaded co-citation
             * graph used to reset on every visit to References and back.
             * Graph and Similar Papers are fetched and mounted on first visit.
             */}
            <div style={{ display: resultsTab === 'references' ? 'block' : 'none' }}>
              <ReferenceList
                references={displayRefs}
                isLoading={isLoadingDetail}
                isCheckComplete={hasEnded}
                runStatus={isInProgress ? 'in_progress' : displayStatus}
                aiOnly={aiOnly}
              />
            </div>
            <div style={{ display: resultsTab === 'corrections' ? 'block' : 'none' }}>
              {/* Keyed: its decisions belong to one check. */}
              <CorrectionsView
                key={`corrections-${selectedCheckId}`}
                references={displayRefs}
                isCheckComplete={hasEnded}
                runStatus={isInProgress ? 'in_progress' : displayStatus}
                aiOnly={aiOnly}
              />
            </div>
            <div style={{ display: resultsTab === 'graph' ? 'block' : 'none' }}>
              {/* Keyed: added nodes and the selection belong to one check. */}
              {visitedTabs.graph && <GraphView key={`graph-${selectedCheckId}`} references={displayRefs} paperTitle={displayPaperTitle} />}
            </div>
            <div style={{ display: resultsTab === 'similar' ? 'block' : 'none' }}>
              {/* ResearchRabbit-style Explore graph entry (#68): opens a
                  fullscreen overlay graphing the similar / cites&refs
                  neighbourhood of this check's references, by year. */}
              <div className="flex justify-end mb-2">
                <button
                  type="button"
                  onClick={() => setShowExplore(true)}
                  className="rc-btn rc-btn-outline rc-control"
                  title="Open a fullscreen graph of similar / cited papers, positioned by year"
                >
                  Explore graph <Icon name="arrow-right" size={14} />
                </button>
              </div>
              {visitedTabs.similar && <SimilarPapersPanel
                key={`similar-${selectedCheckId}`}
                references={displayRefs}
                paperTitle={displayPaperTitle}
                paperSource={displayPaperSource}
                checkId={(selectedCheckId && selectedCheckId > 0) ? selectedCheckId : currentCheckId}
                onCheckPaper={(source) => {
                  openPaper(/^https?:\/\//.test(String(source || '')) ? source : `https://arxiv.org/abs/${source}`)
                }}
              />}
            </div>
          </div>
        )}
        </>
        )}
      </div>

      {/* ResearchRabbit-style Explore graph overlay (#68) — graphs the
          similar / cites&refs neighbourhood of the current check's
          references, positioned + coloured by year. Real data only. */}
      {showExplore && (
        <ExploreGraphView
          references={displayRefs}
          paperTitle={displayPaperTitle}
          paperSource={displayPaperSource}
          onClose={() => setShowExplore(false)}
        />
      )}

      {showScrollTop && (
        <button
          type="button"
          onClick={scrollToTop}
          className="rc-fab no-hover-fx"
          title="Scroll to top"
          aria-label="Scroll to top"
        >
          <GlassSurface kind="control" />
          <Icon name="arrow-up" size={18} />
        </button>
      )}
    </main>
  )
}
