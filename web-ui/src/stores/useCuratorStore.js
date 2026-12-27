import { create } from 'zustand'

/** Visibility and hand-over state of the "Full text and datasets" workspace. */
export const useCuratorStore = create((set) => ({
  isOpen: false,
  tab: 'fulltext', // 'fulltext' | 'datasets'
  fullTextRunId: null,
  datasetRunId: null,
  // A new dataset being set up: { table, papers, title } or null.
  draft: null,

  open: () => set({ isOpen: true }),
  close: () => set({ isOpen: false }),
  setTab: (tab) => set({ tab }),
  setFullTextRun: (fullTextRunId) => set({ fullTextRunId }),
  openDataset: (datasetRunId) => set({ datasetRunId, draft: null, tab: 'datasets' }),
  startDraft: (draft = {}) => set({ draft, datasetRunId: null, tab: 'datasets' }),
  clearDraft: () => set({ draft: null }),
}))
