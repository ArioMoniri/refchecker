import { create } from 'zustand'
import { createDraft } from '../components/Curator/model'

/** Visibility and hand-over state of the "Full text and datasets" workspace. */
export const useCuratorStore = create((set) => ({
  isOpen: false,
  tab: 'fulltext', // 'fulltext' | 'datasets'
  fullTextRunId: null,
  datasetRunId: null,
  // A new dataset being set up (see createDraft), kept until it starts or is
  // discarded, also while another tab or run is shown.
  draft: null,
  draftOpen: false,
  // Set when the user goes to another view, so that it takes the focus once.
  moveFocus: false,

  open: () => set({ isOpen: true }),
  close: () => set({ isOpen: false }),
  setTab: (tab) => set({ tab }),
  setFullTextRun: (fullTextRunId) => set({ fullTextRunId }),
  openDataset: (datasetRunId) => set({ datasetRunId, draftOpen: false, tab: 'datasets', moveFocus: true }),
  startDraft: (seed) => set({ draft: createDraft(seed), draftOpen: true, tab: 'datasets', moveFocus: true }),
  resumeDraft: () => set({ draftOpen: true, tab: 'datasets', moveFocus: true }),
  /** Papers found in the finder: into the setup in progress, or a new one. */
  addToDraft: (papers) => set((state) => {
    const draft = state.draft || createDraft()
    const known = new Set(draft.papers.map((paper) => paper.spec.toLowerCase()))
    return { draft: { ...draft, papers: [...draft.papers, ...papers.filter((paper) => !known.has(paper.spec.toLowerCase()))] },
      draftOpen: true, tab: 'datasets', moveFocus: true }
  }),
  updateDraft: (values) => set((state) => (state.draft ? { draft: { ...state.draft, ...values } } : {})),
  clearDraft: () => set({ draft: null, draftOpen: false }),
  focusMoved: () => set({ moveFocus: false }),
}))
