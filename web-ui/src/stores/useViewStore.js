import { create } from 'zustand'

/**
 * Which top-level view fills the main panel. The switch lives in the top bar
 * and the view in MainPanel, so the choice is shared here.
 */
export const useViewStore = create((set) => ({
  view: 'check', // 'check' | 'seen'
  setView: (view) => set({ view }),
}))
