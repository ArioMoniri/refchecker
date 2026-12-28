import { create } from 'zustand'

/**
 * Which references are being checked again right now, per check.
 *
 * Two requests for one reference can answer in either order, and the later
 * answer would win here and on the server. So while one runs, nothing else may
 * change that reference. This lives outside the views because a request goes on
 * when the reader switches tabs or opens another check.
 */
const keyOf = (checkId, refId) => `${checkId}:${refId}`

export const useRecheckStore = create((set, get) => ({
  running: {},
  // Results the server did not store, in words for the reader, per check. Here
  // for the same reason: the row they are about may be gone.
  notStored: {},
  isRunning: (checkId, refId) => !!get().running[keyOf(checkId, refId)],
  start: (checkId, refId) => set(({ running }) => ({ running: { ...running, [keyOf(checkId, refId)]: true } })),
  finish: (checkId, refId) => set(({ running }) => {
    const { [keyOf(checkId, refId)]: _done, ...rest } = running
    return { running: rest }
  }),
  reportNotStored: (checkId, text) => set(({ notStored }) => ({
    notStored: { ...notStored, [checkId]: [...(notStored[checkId] || []), text] },
  })),
  clearNotStored: (checkId) => set(({ notStored }) => {
    const { [checkId]: _read, ...rest } = notStored
    return { notStored: rest }
  }),
}))

/** `isRunning(refId)` and `any` for one check. */
export function useRunningRechecks(checkId) {
  const running = useRecheckStore(s => s.running)
  return {
    isRunning: (refId) => !!running[keyOf(checkId, refId)],
    any: Object.keys(running).some(key => key.startsWith(`${checkId}:`)),
  }
}
