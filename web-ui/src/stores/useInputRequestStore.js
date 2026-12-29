import { create } from 'zustand'
import { useViewStore } from './useViewStore'
import { useHistoryStore } from './useHistoryStore'

/**
 * A paper handed to the "Check paper references" form from elsewhere: a drop on
 * the window, "Open with", a similar paper, or "Check again".
 *
 * The form is only on screen in the new-check view, so the request waits here
 * until the form has mounted and taken it.
 */
export const useInputRequestStore = create((set) => ({
  request: null, // { files: File[] } | { url: string }
  take: () => set({ request: null }),
  open: (request) => {
    set({ request })
    useViewStore.getState().setView('check')
    useHistoryStore.getState().ensureNewRefcheckItem()
    useHistoryStore.getState().selectCheck(-1)
  },
}))

export const openFiles = (files) => {
  const list = Array.from(files || []).filter(Boolean)
  if (list.length > 0) useInputRequestStore.getState().open({ files: list })
}

export const openPaper = (source) => {
  const text = String(source || '').trim()
  if (text) useInputRequestStore.getState().open({ url: text })
}
