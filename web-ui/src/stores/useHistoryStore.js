import { create } from 'zustand'
import { logger } from '../utils/logger'
import * as api from '../utils/api'
import { errorText } from '../utils/errorText'
import { useCheckStore } from './useCheckStore'
import { refRequestId } from '../utils/referenceIdentity'
import { computeReferenceStats } from '../utils/referenceStatus'

const countWithResult = (refs) => computeReferenceStats(refs, true)?.totalProcessed || 0

const HISTORY_PAGE = 50

const DETAIL_CACHE_TTL_MS = 30 * 1000

const withoutKeys = (cache, ids) => Object.fromEntries(
  Object.entries(cache).filter(([id]) => !ids.map(String).includes(id)),
)

/**
 * Store for check history management
 */
export const useHistoryStore = create((set, get) => ({
  // State
  history: [],
  selectedCheckId: null,
  selectedCheck: null,
  // Batch summary selection (v0.7.45). When the user clicks a Batch
  // row header in the sidebar, this gets set and the MainPanel
  // renders BatchSummaryView instead of the normal check view.
  // Clicking a child paper in the batch sets selectedCheckId AND
  // remembers selectedBatchId so the per-paper view can render a
  // "← Back to batch" link.
  selectedBatchId: null,
  selectedBatch: null, // { batch_id, batch_label?, total, checks: [...] }
  isLoadingBatch: false,
  batchError: null, // set when selectBatch fails/times out so the view can offer Retry
  isLoading: false,
  isLoadingDetail: false,
  detailCache: {}, // checkId -> { check, fetchedAt }
  error: null,
  detailError: null, // { id, message }: the check that could not be opened, and why
  historyLimit: HISTORY_PAGE, // how many of the newest checks the sidebar asks for
  hasOlder: false,
  isLoadingOlder: false,
  placeholderAdded: false, // tracks whether we've already injected the placeholder automatically
  scrollTrigger: 0, // incremented to trigger scroll-to-top in HistoryList

  // Actions
  fetchHistory: async (limit = get().historyLimit) => {
    logger.info('HistoryStore', 'fetchHistory called')
    set({ isLoading: true, error: null })
    try {
      const response = await api.getHistory(limit)
      const fetched = response.data
      let historyWorking = Array.isArray(fetched) ? [...fetched] : []
      const hasOlder = historyWorking.length >= limit
      const checkState = useCheckStore.getState()
      const hasActiveCheck = checkState.status === 'checking' && !!checkState.currentCheckId
      const activeInList = hasActiveCheck && historyWorking.some(item => item.id === checkState.currentCheckId)

      // If backend now shows the current check as finished, hydrate CheckStore with the latest detail
      const currentItem = historyWorking.find(item => item.id === checkState.currentCheckId)
      if (currentItem && hasActiveCheck && currentItem.status !== 'in_progress') {
        logger.info('HistoryStore', 'Detected completed/non-in-progress state for current check, hydrating detail', { id: currentItem.id, status: currentItem.status })
        try {
          const detail = (await api.getCheckDetail(currentItem.id)).data

          const verifiedCount = Math.max((detail.total_refs || 0) - (detail.errors_count || 0) - (detail.warnings_count || 0) - (detail.suggestions_count || 0) - (detail.unverified_count || 0), 0)

          // A run stopped early may have saved nothing. Keep the references it
          // had listed; without a result they read "Not checked".
          const saved = Array.isArray(detail.results) ? detail.results : []
          const kept = saved.length > 0 || detail.status === 'completed' ? saved : checkState.references
          const totalRefs = Math.max(detail.total_refs || 0, kept.length)
          const processedRefs = detail.processed_refs
            ?? (detail.status === 'completed' ? totalRefs : countWithResult(kept))

          useCheckStore.setState({
            status: detail.status || 'completed',
            statusMessage: { cancelled: 'Check cancelled', error: 'Check failed' }[detail.status] || 'Check completed',
            currentCheckId: detail.id,
            paperTitle: detail.paper_title,
            paperSource: detail.paper_source,
            references: kept.map((ref, index) => ({
              ...ref,
              index,
              errors: ref.errors || [],
              warnings: ref.warnings || [],
              authoritative_urls: ref.authoritative_urls || [],
            })),
            stats: {
              total_refs: totalRefs,
              processed_refs: processedRefs,
              verified_count: verifiedCount,
              errors_count: detail.errors_count || 0,
              warnings_count: detail.warnings_count || 0,
              suggestions_count: detail.suggestions_count || 0,
              unverified_count: detail.unverified_count || 0,
              hallucination_count: detail.hallucination_count || 0,
              refs_with_issues: detail.refs_with_issues || 0,
              refs_verified: detail.refs_verified || verifiedCount,
              progress_percent: totalRefs > 0 ? Math.min((processedRefs / totalRefs) * 100, 100) : 0,
            },
            aiDetection: detail.ai_detection || null,
            watermark: detail.watermark || null,
            completedCheckId: detail.status === 'completed' ? detail.id : null,
          })
        } catch (hydrateErr) {
          logger.error('HistoryStore', 'Failed to hydrate current check detail', hydrateErr)
        }
      }

      // For in_progress items, fetch detail to get current progress and results
      const inProgressItems = historyWorking
        .filter(item => item.status === 'in_progress')
        .slice(0, 5) // cap to avoid excessive calls

      for (const item of inProgressItems) {
        try {
          const detail = (await api.getCheckDetail(item.id)).data
          
          // Prefer backend progress; processed count is pipeline progress, not a
          // status bucket. The fallback is only for older API responses.
          const results = Array.isArray(detail.results) ? detail.results : []
          const processedRefs = detail.processed_refs ?? results.filter(r => r && r.status && r.status !== 'pending' && r.status !== 'checking').length
          
          // Update the item with full progress info
          historyWorking = historyWorking.map(h => h.id === item.id
            ? {
                ...h,
                status: detail.status || 'in_progress',
                total_refs: detail.total_refs || 0,
                processed_refs: processedRefs,
                errors_count: detail.errors_count || 0,
                warnings_count: detail.warnings_count || 0,
                suggestions_count: detail.suggestions_count || 0,
                unverified_count: detail.unverified_count || 0,
              hallucination_count: detail.hallucination_count || 0,
                refs_with_errors: detail.refs_with_errors || 0,
                refs_with_warnings_only: detail.refs_with_warnings_only || 0,
                results: results, // Store results for display
                session_id: item.session_id, // Preserve session_id from history API
              }
            : h)
          
          // Register this session for WebSocket reconnection
          if (item.session_id && detail.status === 'in_progress') {
            useCheckStore.getState().registerSession(item.session_id, item.id)
          }
          
          logger.info('HistoryStore', 'Loaded progress for in_progress item', { 
            id: item.id, 
            status: detail.status, 
            total_refs: detail.total_refs,
            processed_refs: processedRefs,
            session_id: item.session_id
          })
        } catch (err) {
          logger.warn('HistoryStore', 'Failed to load in_progress item detail', { id: item.id, error: err?.message })
        }
      }


      // If backend didn't return the active check yet, inject a client-side placeholder
      const historyWithActive = (!activeInList && hasActiveCheck)
        ? [{
            id: checkState.currentCheckId,
            paper_title: checkState.paperTitle || checkState.paperSource || 'In-progress check',
            paper_source: checkState.paperSource || '',
            custom_label: null,
            timestamp: new Date().toISOString(),
            total_refs: checkState.stats?.total_refs || 0,
            errors_count: checkState.stats?.errors_count || 0,
            warnings_count: checkState.stats?.warnings_count || 0,
            suggestions_count: checkState.stats?.suggestions_count || 0,
            unverified_count: checkState.stats?.unverified_count || 0,
            hallucination_count: checkState.stats?.hallucination_count || 0,
            llm_provider: null,
            llm_model: null,
            status: 'in_progress',
            source_type: 'url',
            placeholder: false,
          }, ...historyWorking]
        : historyWorking
      if (!activeInList && hasActiveCheck) {
        logger.info('HistoryStore', 'Injected active check into history', { id: checkState.currentCheckId })
      }
      
      logger.info('HistoryStore', `Fetched ${historyWithActive.length} items (including injected) from API`)
      
      // Merge fetched history with in-memory state, preserving WebSocket-provided updates
      // that are "more complete" (e.g., completed > in_progress)
      const statusPriority = { 'completed': 3, 'error': 2, 'cancelled': 2, 'in_progress': 1, 'idle': 0 }
      const currentHistory = get().history
      
      // First, merge fetched items with existing in-memory state
      const mergedHistory = historyWithActive.map(fetched => {
        const existing = currentHistory.find(h => h.id === fetched.id)
        if (!existing) return fetched
        
        // If in-memory status is "more complete" than fetched, preserve in-memory data
        const existingPriority = statusPriority[existing.status] ?? 0
        const fetchedPriority = statusPriority[fetched.status] ?? 0
        
        if (existingPriority > fetchedPriority) {
          logger.info('HistoryStore', `Preserving in-memory status for ${fetched.id}`, { 
            inMemory: existing.status, 
            fetched: fetched.status 
          })
          return { ...fetched, ...existing }
        }
        // For in_progress items, always prefer in-memory data over API data.
        // WebSocket delivers real-time stats (refs_with_errors, etc.) that
        // the DB may not have persisted yet (saves happen every 3 refs).
        // Without this, API polling overwrites live WS values with stale data.
        if (existing.status === 'in_progress' && fetched.status === 'in_progress') {
          return { ...fetched, ...existing }
        }
        return fetched
      })
      
      // Also preserve any locally-added items (e.g., just-started checks) that aren't in the fetch results yet
      // Only preserve items that are in_progress (active checks) - completed/error items not in API were deleted
      // The "New refcheck" row lives only here; a refresh must not take it away.
      const placeholder = currentHistory.find(h => h.id === -1)
      const fetchedIds = new Set(historyWithActive.map(h => h.id))
      const localOnlyItems = currentHistory.filter(h => 
        h.id !== -1 && 
        !fetchedIds.has(h.id) && 
        h.status === 'in_progress'  // Only preserve in-progress items (newly started checks)
      )
      if (localOnlyItems.length > 0) {
        logger.info('HistoryStore', `Preserving ${localOnlyItems.length} locally-added items not yet in API`)
        // Add them at the beginning (most recent first)
        mergedHistory.unshift(...localOnlyItems)
      }
      
      if (placeholder) mergedHistory.unshift(placeholder)
      set({ history: mergedHistory, hasOlder, isLoading: false })
      logger.info('HistoryStore', `Set ${mergedHistory.length} history items (merged)`)

      // Keep selected check detail in sync with updated history status
      const { selectedCheckId, selectedCheck } = get()
      const selectedFromList = historyWithActive.find(h => h.id === selectedCheckId)
      const statusChanged = selectedFromList && selectedCheck && selectedFromList.status !== selectedCheck.status
      const needsDetailRefresh = selectedCheckId !== null && selectedCheckId !== -1 && (statusChanged || !selectedCheck)

      if (needsDetailRefresh) {
        logger.info('HistoryStore', `Refreshing selected check ${selectedCheckId} after history fetch`)
        try {
          const detailResp = await api.getCheckDetail(selectedCheckId)
          const check = detailResp.data

          // Only adopt session if this is a reconnection (not the session we just started)
          // Don't adopt if we're already checking (means we just started a new check)
          const checkStoreState = useCheckStore.getState()
          const isAlreadyChecking = checkStoreState.status === 'checking'
          const isSameSession = checkStoreState.sessionId === check.session_id
          if (check.status === 'in_progress' && check.session_id && !isAlreadyChecking && !isSameSession) {
            useCheckStore.getState().adoptSession(check)
          }

          set({ selectedCheck: check })
        } catch (err) {
          logger.error('HistoryStore', `Failed to refresh selected check ${selectedCheckId}`, err)
        }
      }
    } catch (error) {
      logger.error('HistoryStore', 'Failed to fetch history', error)
      set({ error: error.message, isLoading: false })
    }
  },
  
  // Called once on app startup to ensure placeholder exists
  initializeWithPlaceholder: async (limit = get().historyLimit) => {
    const state = get()
    if (state.placeholderAdded) {
      logger.info('HistoryStore', 'Placeholder already added, skipping initialization')
      return
    }
    
    // Mark as added immediately to prevent duplicate calls
    set({ placeholderAdded: true, isLoading: true, error: null })
    
    logger.info('HistoryStore', 'Starting initializeWithPlaceholder API call')
    
    // Retry logic with exponential backoff for server startup race condition
    const maxRetries = 5
    const baseDelay = 1000 // 1 second
    let lastError = null
    
    for (let attempt = 1; attempt <= maxRetries; attempt++) {
      try {
        logger.info('HistoryStore', `Attempting to fetch history (attempt ${attempt}/${maxRetries})`)
        
        // Create a timeout promise for this attempt
        const timeoutPromise = new Promise((_, reject) => 
          setTimeout(() => reject(new Error('Connection timeout')), 10000)
        )
        
        const response = await Promise.race([
          api.getHistory(limit),
          timeoutPromise
        ])
        
        // Success! Process the response
        const fetched = response.data
        let historyWorking = Array.isArray(fetched) ? [...fetched] : []

        // For in_progress items, fetch detail to get current progress and results
        const inProgressItems = historyWorking
          .filter(item => item.status === 'in_progress')
          .slice(0, 5)

        for (const item of inProgressItems) {
          try {
            const detail = (await api.getCheckDetail(item.id)).data
            
            // Prefer backend progress; processed count is pipeline progress, not
            // a status bucket. The fallback is only for older API responses.
            const results = Array.isArray(detail.results) ? detail.results : []
            const processedRefs = detail.processed_refs ?? results.filter(r => r && r.status && r.status !== 'pending' && r.status !== 'checking').length
            
            // Update the item with full progress info
            historyWorking = historyWorking.map(h => h.id === item.id
              ? {
                  ...h,
                  status: detail.status || 'in_progress',
                  total_refs: detail.total_refs || 0,
                  processed_refs: processedRefs,
                  errors_count: detail.errors_count || 0,
                  warnings_count: detail.warnings_count || 0,
                  suggestions_count: detail.suggestions_count || 0,
                  unverified_count: detail.unverified_count || 0,
              hallucination_count: detail.hallucination_count || 0,
                  refs_with_errors: detail.refs_with_errors || 0,
                  refs_with_warnings_only: detail.refs_with_warnings_only || 0,
                  results: results,
                  session_id: item.session_id,
                }
              : h)
            
            // Register this session for WebSocket reconnection
            if (item.session_id && detail.status === 'in_progress') {
              useCheckStore.getState().registerSession(item.session_id, item.id)
            }
            
            logger.info('HistoryStore', 'Startup: loaded progress for in_progress item', { 
              id: item.id, 
              status: detail.status, 
              total_refs: detail.total_refs,
              processed_refs: processedRefs,
              session_id: item.session_id
            })
          } catch (err) {
            logger.warn('HistoryStore', 'Startup: failed to load in_progress item detail', { id: item.id, error: err?.message })
          }
        }

        logger.info('HistoryStore', `Fetched ${historyWorking.length} items, adding placeholder`)
        
        const placeholder = {
          id: -1,
          paper_title: 'New refcheck',
          paper_source: '',
          custom_label: null,
          timestamp: null,
          total_refs: 0,
          errors_count: 0,
          warnings_count: 0,
          suggestions_count: 0,
          unverified_count: 0,
          hallucination_count: 0,
          llm_provider: null,
          llm_model: null,
          status: 'idle',
          source_type: 'url',
          placeholder: true,
        }
        
        set({
          history: [placeholder, ...historyWorking],
          hasOlder: historyWorking.length >= limit,
          isLoading: false,
          error: null,
          selectedCheckId: -1,
          selectedCheck: null,
        })
        logger.info('HistoryStore', `Initialized with placeholder and ${historyWorking.length} history items`)
        return // Success - exit the function
        
      } catch (error) {
        lastError = error
        logger.warn('HistoryStore', `Attempt ${attempt}/${maxRetries} failed: ${error.message}`)
        
        if (attempt < maxRetries) {
          // Exponential backoff: 1s, 2s, 4s, 8s, 16s
          const delay = baseDelay * Math.pow(2, attempt - 1)
          logger.info('HistoryStore', `Retrying in ${delay}ms...`)
          await new Promise(resolve => setTimeout(resolve, delay))
        }
      }
    }
    
    // All retries exhausted - initialize with placeholder only
    logger.error('HistoryStore', `Failed to fetch history after ${maxRetries} attempts`, lastError)
    
    const placeholder = {
      id: -1,
      paper_title: 'New refcheck',
      paper_source: '',
      custom_label: null,
      timestamp: null,
      total_refs: 0,
      errors_count: 0,
      warnings_count: 0,
      suggestions_count: 0,
      unverified_count: 0,
          hallucination_count: 0,
      llm_provider: null,
      llm_model: null,
      status: 'idle',
      source_type: 'url',
      placeholder: true,
    }
    
    set({ 
      history: [placeholder],
      error: `Failed to connect to server after ${maxRetries} attempts. History will load when server is available.`, 
      isLoading: false,
      selectedCheckId: -1,
      selectedCheck: null,
    })
    
    // Schedule a background retry to fetch history once server is up
    setTimeout(() => {
      logger.info('HistoryStore', 'Background retry: attempting to fetch history')
      get().fetchHistory()
    }, 5000)
  },

  showOlder: async () => {
    set(state => ({ historyLimit: state.historyLimit + HISTORY_PAGE, isLoadingOlder: true }))
    await get().fetchHistory()
    set({ isLoadingOlder: false })
  },

  selectCheck: async (id, opts) => {
    const force = !!(opts && opts.force)
    // Special placeholder for starting a new check without hitting the API
    if (id === -1) {
      set({ selectedCheckId: -1, selectedCheck: null, isLoadingDetail: false, error: null })
      return
    }

    set({ detailError: null })
    const stateSnapshot = get()
    const existingHistoryItem = stateSnapshot.history.find(h => h.id === id)
    const cachedDetail = stateSnapshot.detailCache[id]
    const cacheIsFresh = !!(cachedDetail && (Date.now() - cachedDetail.fetchedAt) < DETAIL_CACHE_TTL_MS)

    // v0.7.54 (per full-stack review): clear selectedBatchId if the
    // newly-selected check doesn't belong to the same batch. Without
    // this the "← Back to batch" link from MainPanel leaked onto
    // unrelated checks after the user navigated away from a batch
    // child via the sidebar.
    const stale = stateSnapshot.selectedBatchId
    if (stale) {
      // v0.7.56 (per full-stack review round 3): only clear when we
      // KNOW the target's batch_id differs. If existingHistoryItem is
      // undefined (cold-load, history still hydrating), don't clear —
      // a fast click on a batch child during boot was wrongly nulling
      // the batch context.
      if (existingHistoryItem) {
        const targetBatchId = existingHistoryItem.batch_id || null
        if (targetBatchId !== stale) {
          set({ selectedBatchId: null, selectedBatch: null })
        }
      }
    }

    // If user re-selects the currently shown check, avoid unnecessary work —
    // unless caller forces a refetch (e.g. after Apply Fix / Re-verify, where
    // the live results must update the badge + summary tiles).
    if (!force && stateSnapshot.selectedCheckId === id && stateSnapshot.selectedCheck && !stateSnapshot.isLoadingDetail) {
      return
    }

    // Fast-path for recently loaded completed/cancelled/error checks.
    if (!force && cacheIsFresh && cachedDetail?.check?.status !== 'in_progress') {
      set({ selectedCheckId: id, selectedCheck: cachedDetail.check, isLoadingDetail: false, error: null })
      return
    }

    // If we have an in-progress check with results in memory, use that directly without API call
    if (existingHistoryItem?.status === 'in_progress' && existingHistoryItem?.results?.length > 0) {
      set({ 
        selectedCheckId: id, 
        selectedCheck: existingHistoryItem, 
        isLoadingDetail: false, 
        error: null 
      })
      return
    }

    // Refreshing the check that is on screen: leave it there until the new data
    // arrives. Swapping in the loading state would empty the list and send the
    // reader back to the top of the page.
    const refreshInPlace = force && stateSnapshot.selectedCheckId === id && !!stateSnapshot.selectedCheck

    // Show whatever local data we have immediately to reduce perceived selection latency.
    if (existingHistoryItem && !refreshInPlace) {
      const hasLocalResults = Array.isArray(existingHistoryItem.results) && existingHistoryItem.results.length > 0
      set({
        selectedCheckId: id,
        selectedCheck: existingHistoryItem,
        isLoadingDetail: !hasLocalResults,
        error: null,
      })

      // Completed checks with local results are normally already fully
      // viewable — skip the API roundtrip. But `force` callers (Remove,
      // Restore, Apply Fix, Re-verify) need the *server's* fresh results
      // to land so the HealthBadge and Summary counters track the
      // mutation; without this short-circuit bypass, the optimistic UI
      // update gets reverted by stale local data on the next reload.
      if (!force && hasLocalResults && existingHistoryItem.status !== 'in_progress') {
        return
      }
    }

    // Set selectedCheckId immediately so UI can react
    if (!refreshInPlace) set({ selectedCheckId: id, isLoadingDetail: true, error: null })
    try {
      logger.info('HistoryStore', `Loading check details for ${id}`)
      const response = await api.getCheckDetail(id)
      const check = response.data
      
      // Only adopt session if this is a reconnection (not the session we just started)
      // Don't adopt if we're already checking (means we just started a new check)
      const checkStoreState = useCheckStore.getState()
      const isAlreadyChecking = checkStoreState.status === 'checking'
      const isSameSession = checkStoreState.sessionId === check.session_id
      if (check.status === 'in_progress' && check.session_id && !isAlreadyChecking && !isSameSession) {
        useCheckStore.getState().adoptSession(check)
      }

      // Sync history list item, but DON'T overwrite WebSocket updates with stale backend data
      // Use priority-based merge: completed > in_progress, and higher counts win
      const statusPriority = { 'completed': 3, 'error': 2, 'cancelled': 2, 'in_progress': 1, 'idle': 0 }
      
      set(state => {
        const existingItem = state.history.find(h => h.id === id)
        const existingPriority = statusPriority[existingItem?.status] ?? 0
        const fetchedPriority = statusPriority[check.status] ?? 0
        
        // If in-memory has higher priority status, or same status with more progress data, keep in-memory
        const existingProcessed = existingItem?.processed_refs || 0
        const fetchedProcessed = check.processed_refs || 0
        const keepExisting = existingItem && (
          existingPriority > fetchedPriority ||
          (existingPriority === fetchedPriority && existingItem.status === 'in_progress' && existingProcessed > fetchedProcessed)
        )
        
        // For selectedCheck, merge in-memory data into fetched results
        // Only prefer in-memory results for in-progress checks where WS updates are fresher.
        // For completed/error/cancelled, the API has the authoritative final results.
        const existingResults = existingItem?.results || []
        const fetchedResults = check.results || []
        const isInProgress = existingItem?.status === 'in_progress' || check.status === 'in_progress'
        const useExistingResults = isInProgress && existingResults.length > 0 && 
          (fetchedResults.length === 0 || existingResults.length >= fetchedResults.length)
        
        const mergedSelectedCheck = keepExisting && existingItem.status === 'in_progress'
          ? { 
              ...check, 
              status: existingItem.status,
              total_refs: existingItem.total_refs || check.total_refs,
              processed_refs: existingItem.processed_refs || check.processed_refs,
              errors_count: existingItem.errors_count ?? check.errors_count,
              warnings_count: existingItem.warnings_count ?? check.warnings_count,
              suggestions_count: existingItem.suggestions_count ?? check.suggestions_count,
              unverified_count: existingItem.unverified_count ?? check.unverified_count,
              hallucination_count: existingItem.hallucination_count ?? check.hallucination_count ?? 0,
              results: useExistingResults ? existingResults : fetchedResults,
            }
          : {
              ...check,
              // Even if not keeping existing status, preserve results if in-memory has more
              results: useExistingResults ? existingResults : fetchedResults,
            }
        
        return {
          // The reader may have opened another check while this one loaded.
          ...(state.selectedCheckId === id
            ? { selectedCheck: mergedSelectedCheck, isLoadingDetail: false }
            : {}),
          detailCache: {
            ...state.detailCache,
            [id]: { check: mergedSelectedCheck, fetchedAt: Date.now() },
          },
          history: state.history.map(h =>
            h.id === id
              ? keepExisting
                ? {
                    ...h,
                    // Keep fresher in-memory status/progress, but ensure results are present
                    // so sidebar counts can be derived with the same logic as Summary.
                    results: h.results?.length ? h.results : (useExistingResults ? existingResults : fetchedResults),
                    paper_title: check.paper_title || h.paper_title,
                  }
                : {
                    ...h,
                    status: check.status,
                    total_refs: check.total_refs,
                    processed_refs: check.processed_refs,
                    errors_count: check.errors_count,
                    warnings_count: check.warnings_count,
                    suggestions_count: check.suggestions_count,
                    unverified_count: check.unverified_count,
                    hallucination_count: check.hallucination_count || 0,
                    refs_with_errors: check.refs_with_errors,
                    refs_with_warnings_only: check.refs_with_warnings_only,
                    results: useExistingResults ? existingResults : fetchedResults,
                    paper_title: check.paper_title || h.paper_title,
                  }
              : h
          ),
        }
      })
      logger.info('HistoryStore', 'Check details loaded and history synced', { 
        title: check.paper_title,
        refs: check.total_refs,
        status: check.status,
      })
    } catch (error) {
      logger.error('HistoryStore', 'Failed to load check details', error)
      if (get().selectedCheckId === id) set({ detailError: { id, message: errorText(error) }, isLoadingDetail: false })
    }
  },

  clearSelection: () => {
    set({ selectedCheckId: null, selectedCheck: null, selectedBatchId: null, selectedBatch: null })
  },

  // Select a batch — opens the BatchSummaryView in MainPanel. Also
  // fetches the batch detail so the view can render immediately.
  selectBatch: async (batchId) => {
    if (!batchId) {
      set({ selectedBatchId: null, selectedBatch: null, batchError: null })
      return
    }
    set({ selectedBatchId: batchId, selectedCheckId: null, selectedCheck: null, isLoadingBatch: true, batchError: null })
    try {
      // Hard ceiling so a slow/hung backend can never strand the panel on
      // "Loading batch…" forever — the view surfaces a retryable error
      // instead. 45s is comfortably above a healthy response yet well
      // under the axios default, so the user gets feedback either way.
      const timeoutPromise = new Promise((_, reject) =>
        setTimeout(() => reject(new Error('Batch load timed out — the server may be busy.')), 45000)
      )
      const resp = await Promise.race([api.getBatch(batchId), timeoutPromise])
      // v0.7.55 (per full-stack review round 2): only commit the
      // result if `selectedBatchId` is still THIS batch. Without
      // this guard a rapid sidebar click between selectBatch and
      // its await landed the resolved batch into `selectedBatch`
      // even after `selectCheck` had nulled `selectedBatchId`,
      // leaving an orphan data object that the UI never showed.
      if (get().selectedBatchId === batchId) {
        set({ selectedBatch: resp.data, isLoadingBatch: false, batchError: null })
      } else {
        set({ isLoadingBatch: false })
      }
    } catch (e) {
      logger.error('HistoryStore', 'selectBatch failed', e)
      // v0.7.56 (per full-stack review round 3): same race-token
      // guard on the error path. A failed fetch that resolves AFTER
      // the user navigated away should NOT surface its error toast
      // onto the unrelated view they're now on. We write a dedicated
      // `batchError` (not the shared `error`) so BatchSummaryView can
      // render a Retry affordance instead of an indefinite spinner.
      if (get().selectedBatchId === batchId) {
        const msg = e?.response?.data?.detail || e?.message || 'Failed to load batch'
        set({ isLoadingBatch: false, batchError: msg })
      } else {
        set({ isLoadingBatch: false })
      }
    }
  },

  // Open a child of the currently-selected batch. Keeps selectedBatchId
  // set so the per-paper view can render "← Back to batch".
  openBatchChild: async (checkId) => {
    const currentBatchId = get().selectedBatchId
    // Preserve the batch context — we want selectedBatchId to stick
    // so the BatchBackLink component knows where to navigate back to.
    if (currentBatchId) {
      set({ selectedCheckId: checkId, selectedCheck: null, isLoadingDetail: true, detailError: null })
      // Re-fetch the check detail through the normal selectCheck flow
      // but DON'T clear selectedBatchId.
      try {
        const detail = (await api.getCheckDetail(checkId)).data
        const fetchedAt = Date.now()
        // v0.7.56 (per full-stack review round 3): same race-token
        // guard as selectBatch — a backToBatch click while this
        // getCheckDetail was in flight would otherwise write the
        // resolved detail into selectedCheck even though
        // selectedCheckId has been nulled by backToBatch, leaving
        // orphan data the UI might still render against.
        if (get().selectedCheckId === checkId) {
          set(state => ({
            selectedCheck: detail,
            isLoadingDetail: false,
            detailCache: { ...state.detailCache, [checkId]: { check: detail, fetchedAt } },
          }))
        } else {
          // Cache the fetched detail anyway so a return click is fast,
          // but don't overwrite the now-irrelevant selectedCheck.
          set(state => ({
            detailCache: { ...state.detailCache, [checkId]: { check: detail, fetchedAt } },
          }))
        }
      } catch (e) {
        logger.error('HistoryStore', 'openBatchChild detail fetch failed', e)
        if (get().selectedCheckId === checkId) set({ detailError: { id: checkId, message: errorText(e) }, isLoadingDetail: false })
      }
    } else {
      get().selectCheck(checkId)
    }
  },

  // Return to the batch summary from a child paper.
  backToBatch: () => {
    const batchId = get().selectedBatchId
    if (!batchId) return
    set({ selectedCheckId: null, selectedCheck: null })
    // Re-fetch the batch so progress counters reflect any updates
    // since the user drilled in.
    get().selectBatch(batchId)
  },

  // Replace one row of one check, found by the id the server knows it by. The
  // check need not be the one on screen: an answer can arrive after the reader
  // opened another, where the same id is a different reference. The history
  // entry holds its own copy, which a later visit would show.
  patchReference: (checkId, refId, update) => {
    set(state => {
      const patch = (check) => (check?.id === checkId && Array.isArray(check.results)
        ? {
            ...check,
            results: check.results.map((r, i) => (
              refRequestId(r, i) === String(refId) ? { ...update(r), index: r.index, server_ref_id: r.server_ref_id } : r
            )),
          }
        : check)
      const { [checkId]: _stale, ...detailCache } = state.detailCache
      return { selectedCheck: patch(state.selectedCheck), history: state.history.map(patch), detailCache }
    })
  },

  // Optimistically drop a reference from the historical-view results so the
  // HealthBadge / list move the instant the user clicks Remove (displayRefs
  // reads selectedCheck.results for non-current checks). reloadCheck() reconciles
  // with the server afterwards.
  optimisticRemoveReference: (checkId, refId) => {
    const { selectedCheck } = get()
    if (selectedCheck?.id !== checkId || !Array.isArray(selectedCheck.results)) return
    const next = selectedCheck.results.filter((r, i) => refRequestId(r, i) !== String(refId))
    if (next.length !== selectedCheck.results.length) {
      set({ selectedCheck: { ...selectedCheck, results: next } })
    }
  },

  updateLabel: async (id, label) => {
    if (id === -1) return // don't persist or label the placeholder
    try {
      logger.info('HistoryStore', `Updating label for ${id}`, { label })
      await api.updateCheckLabel(id, label)
      
      set(state => ({
        history: state.history.map(h => 
          h.id === id ? { ...h, custom_label: label } : h
        ),
        selectedCheck: state.selectedCheck?.id === id 
          ? { ...state.selectedCheck, custom_label: label }
          : state.selectedCheck,
        // Opening it again must not bring the old name back.
        detailCache: withoutKeys(state.detailCache, [id]),
      }))
      
      logger.info('HistoryStore', 'Label updated')
    } catch (error) {
      logger.error('HistoryStore', 'Failed to update label', error)
      throw error
    }
  },

  // Both throw when the server refuses, so the caller can say so.
  updateBatchLabel: async (batchId, label) => {
    await api.updateBatchLabel(batchId, label)
    set(state => ({
      history: state.history.map(h => (h.batch_id === batchId ? { ...h, batch_label: label } : h)),
      selectedBatch: state.selectedBatch?.batch_id === batchId
        ? { ...state.selectedBatch, batch_label: label }
        : state.selectedBatch,
    }))
  },

  deleteBatch: async (batchId) => {
    await api.deleteBatch(batchId)
    const { history, selectedCheckId, selectedBatchId, selectedBatch } = get()
    const gone = new Set([...history.filter(h => h.batch_id === batchId), ...(selectedBatch?.batch_id === batchId ? selectedBatch.checks || [] : [])].map(c => c.id))
    if (gone.has(useCheckStore.getState().currentCheckId)) useCheckStore.getState().reset()
    set(state => ({
      history: state.history.filter(h => !gone.has(h.id)),
      detailCache: withoutKeys(state.detailCache, [...gone]),
    }))
    if (selectedBatchId === batchId || gone.has(selectedCheckId)) {
      set({ selectedBatchId: null, selectedBatch: null })
      get().ensureNewRefcheckItem()
      get().selectCheck(-1)
    }
  },

  updateHistoryProgress: (id, payload = {}) => {
    if (!id) {
      logger.warn('HistoryStore', 'updateHistoryProgress called with no id')
      return
    }
    const cleanPayload = Object.fromEntries(
      Object.entries(payload).filter(([, value]) => value !== undefined)
    )
    set(state => {
      const nextCache = { ...state.detailCache }
      // Invalidate cached detail when progress/status changes for this check.
      if (nextCache[id] && (
        cleanPayload.status !== undefined ||
        cleanPayload.processed_refs !== undefined ||
        cleanPayload.results !== undefined
      )) {
        delete nextCache[id]
      }

      return {
        history: state.history.map(h => h.id === id ? { ...h, ...cleanPayload } : h),
        selectedCheck: state.selectedCheck?.id === id ? { ...state.selectedCheck, ...cleanPayload } : state.selectedCheck,
        detailCache: nextCache,
      }
    })
  },

  // Update a single reference result within a history item (for concurrent session updates)
  updateHistoryReference: (checkId, refIndex, refData) => {
    if (!checkId || refIndex < 0) {
      logger.warn('HistoryStore', 'updateHistoryReference called with invalid args', { checkId, refIndex })
      return
    }

    const upsertReference = (item) => {
      if (!item) return item
      const size = Math.max(item.results?.length || 0, item.total_refs || 0, refIndex + 1)
      const newResults = Array.from({ length: size }, (_, index) => item.results?.[index] || { index, status: 'pending' })
      newResults[refIndex] = { ...newResults[refIndex], ...refData, index: refIndex }
      return { ...item, results: newResults }
    }
    
    set(state => {
      // Update in history array
      const newHistory = state.history.map(h => {
        if (h.id !== checkId) return h
        return upsertReference(h)
      })
      
      // Update in selectedCheck if it matches
      let newSelectedCheck = state.selectedCheck
      if (state.selectedCheck?.id === checkId) {
        newSelectedCheck = upsertReference(state.selectedCheck)
      }
      
      return { history: newHistory, selectedCheck: newSelectedCheck }
    })
  },

  deleteCheck: async (id) => {
    if (id === -1) {
      // Drop the placeholder locally
      set(state => ({
        history: state.history.filter(h => h.id !== -1),
        selectedCheckId: state.selectedCheckId === -1 ? null : state.selectedCheckId,
        selectedCheck: state.selectedCheckId === -1 ? null : state.selectedCheck,
      }))
      return
    }
    try {
      logger.info('HistoryStore', `Deleting check ${id}`)
      await api.deleteCheck(id)
      // A deleted run must not come back as the active one on the next refresh.
      if (useCheckStore.getState().currentCheckId === id) useCheckStore.getState().reset()
      
      set(state => {
        const deletedIndex = state.history.findIndex(h => h.id === id)
        const newHistory = state.history.filter(h => h.id !== id)
        const wasSelected = state.selectedCheckId === id
        
        // If the deleted item was selected, select the next item in the list
        // (the one that was below it, i.e. the next oldest)
        let newSelectedCheckId = wasSelected ? null : state.selectedCheckId
        let newSelectedCheck = wasSelected ? null : state.selectedCheck
        
        if (wasSelected && newHistory.length > 0) {
          const hasPlaceholder = newHistory.some(h => h.id === -1)
          if (!hasPlaceholder) {
            // Select the item at the same position (next oldest), or last if at end
            const nextIndex = Math.min(deletedIndex, newHistory.length - 1)
            const nextItem = newHistory[nextIndex]
            newSelectedCheckId = nextItem.id
            newSelectedCheck = nextItem
          }
        }
        
        return {
          history: newHistory,
          detailCache: withoutKeys(state.detailCache, [id]),
          selectedCheckId: newSelectedCheckId,
          selectedCheck: newSelectedCheck
        }
      })
      
      // If a new check was auto-selected, fetch its full details
      const state = get()
      if (state.selectedCheckId && state.selectedCheckId !== id && state.selectedCheckId !== -1) {
        // Fetch full details for the auto-selected check
        try {
          const response = await api.getCheckDetail(state.selectedCheckId)
          set({ selectedCheck: response.data })
        } catch (error) {
          logger.error('HistoryStore', 'Failed to fetch auto-selected check details', error)
        }
      }
      
      logger.info('HistoryStore', 'Check deleted')
    } catch (error) {
      logger.error('HistoryStore', 'Failed to delete check', error)
      throw error
    }
  },

  addToHistory: (check) => {
    logger.info('HistoryStore', 'Adding check to history', { id: check.id })
    set(state => ({
      // Remove placeholder when a real check is added
      history: [check, ...state.history.filter(h => h.id !== -1)],
      // Keep placeholderAdded true so placeholder doesn't auto-appear; user must click "New refcheck" button
    }))
  },

  ensureNewRefcheckItem: () => {
    set(state => {
      const exists = state.history.some(h => h.id === -1)
      if (exists) return { ...state, placeholderAdded: true, scrollTrigger: state.scrollTrigger + 1 }
      const placeholder = {
        id: -1,
        paper_title: 'New refcheck',
        paper_source: '',
        custom_label: null,
        timestamp: null,
        total_refs: 0,
        errors_count: 0,
        warnings_count: 0,
        suggestions_count: 0,
        unverified_count: 0,
          hallucination_count: 0,
        llm_provider: null,
        llm_model: null,
        status: 'idle',
        source_type: 'url',
        placeholder: true,
      }
      return { history: [placeholder, ...state.history], placeholderAdded: true, scrollTrigger: state.scrollTrigger + 1 }
    })
  },

  updateHistoryItemTitle: (id, paper_title) => {
    logger.info('HistoryStore', `Updating title for ${id}`, { paper_title })
    set(state => ({
      history: state.history.map(h => 
        h.id === id ? { ...h, paper_title } : h
      ),
      selectedCheck: state.selectedCheck?.id === id 
        ? { ...state.selectedCheck, paper_title }
        : state.selectedCheck
    }))
  },
}))
