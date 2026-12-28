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
  isRunning: (checkId, refId) => !!get().running[keyOf(checkId, refId)],
  start: (checkId, refId) => set(({ running }) => ({ running: { ...running, [keyOf(checkId, refId)]: true } })),
  finish: (checkId, refId) => set(({ running }) => {
    const { [keyOf(checkId, refId)]: _done, ...rest } = running
    return { running: rest }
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
