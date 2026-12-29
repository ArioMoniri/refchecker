import { create } from 'zustand'

/**
 * Visibility + selection for the Research & Benchmark panel.
 *
 * The panel is opened from the sidebar, and from the batch-check form after a
 * research export starts (so the new run is shown straight away).
 */
export const useResearchStore = create((set) => ({
  isOpen: false,
  tab: 'research', // 'research' | 'benchmark'
  selectedRunId: null,
  // Bumped whenever a run is created elsewhere, so an open list refreshes.
  refreshToken: 0,
  // The run on screen as it is now, so its row in the list says the same.
  shownRun: null,
  setShownRun: (shownRun) => set({ shownRun }),

  open: (tab = 'research', runId = null) =>
    set((state) => ({ isOpen: true, tab, selectedRunId: runId, refreshToken: state.refreshToken + 1 })),
  close: () => set({ isOpen: false }),
  setTab: (tab) => set({ tab, selectedRunId: null }),
  selectRun: (runId) => set({ selectedRunId: runId }),
  refresh: () => set((state) => ({ refreshToken: state.refreshToken + 1 })),
}))
