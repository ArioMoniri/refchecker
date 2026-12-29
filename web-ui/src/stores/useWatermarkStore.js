import { create } from 'zustand'
import * as api from '../utils/api'
import { logger } from '../utils/logger'
import { useKeyStore } from './useKeyStore'

/**
 * Opt-in checks for AI marks and leftover chatbot text. All are off by default.
 *
 *  - `chatbotTraces`: search the text for leftover chatbot wording. The server
 *    also does this whenever AI-text detection is on.
 *  - `provenanceMetadata`: read the PDF's metadata and validate its Content
 *    Credentials, on the server.
 *  - `openaiProvenance`: the user's agreement to send the PDF's pictures (never
 *    its text) to OpenAI, with their own key.
 *  - `profile`: the name of a stored key profile for the keyed SynthID-Text
 *    test ('' = don't run it). Only the name is kept in the browser; the keys
 *    live on the server and are never sent back.
 */
const STORAGE_KEY = 'refchecker-watermark'
const DEFAULTS = { profile: '', provenanceMetadata: false, chatbotTraces: false, openaiProvenance: false }

/** Name of the OpenAI key in the browser's key store, kept apart from the LLM one. */
export const OPENAI_PROVENANCE_KEY = 'openai_provenance'

function load() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw) return { ...DEFAULTS, ...JSON.parse(raw) }
  } catch (e) {
    logger.warn('WatermarkStore', 'Failed to load preferences', e)
  }
  return { ...DEFAULTS }
}

function persist(state) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({
      profile: state.profile || '',
      provenanceMetadata: !!state.provenanceMetadata,
      chatbotTraces: !!state.chatbotTraces,
      openaiProvenance: !!state.openaiProvenance,
    }))
  } catch (e) {
    logger.warn('WatermarkStore', 'Failed to persist preferences', e)
  }
}

const errorMessage = (e, fallback) => {
  const detail = e?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : (e?.message || fallback)
}

export const useWatermarkStore = create((set, get) => ({
  ...load(),
  providers: [],
  profiles: [],
  cannotCheck: [],
  c2paLibrary: null,
  disclaimer: '',
  loaded: false,
  busy: false,
  error: null,

  setProfile: (profile) => { set({ profile: profile || '' }); persist(get()) },
  setProvenanceMetadata: (on) => { set({ provenanceMetadata: !!on }); persist(get()) },
  setChatbotTraces: (on) => { set({ chatbotTraces: !!on }); persist(get()) },
  setOpenaiProvenance: (on) => { set({ openaiProvenance: !!on }); persist(get()) },

  fetchProviders: async () => {
    try {
      const { data } = await api.getWatermarkProviders()
      const profiles = Array.isArray(data?.profiles) ? data.profiles : []
      set({
        providers: Array.isArray(data?.providers) ? data.providers : [],
        profiles,
        cannotCheck: Array.isArray(data?.cannot_check) ? data.cannot_check : [],
        c2paLibrary: typeof data?.c2pa_library === 'boolean' ? data.c2pa_library : null,
        disclaimer: data?.disclaimer || '',
        loaded: true,
        error: null,
      })
      // A selected profile that no longer exists would silently not run.
      if (get().profile && !profiles.some((p) => p.name === get().profile)) {
        get().setProfile('')
      }
    } catch (e) {
      set({ error: errorMessage(e, 'Could not load watermark providers') })
    }
  },

  /** Store a profile from its JSON text. Returns true on success. */
  saveProfile: async (jsonText) => {
    let payload
    try {
      payload = JSON.parse(jsonText)
    } catch {
      set({ error: 'That is not valid JSON.' })
      return false
    }
    set({ busy: true, error: null })
    try {
      const { data } = await api.saveWatermarkProfile(payload)
      await get().fetchProviders()
      if (data?.profile?.name) get().setProfile(data.profile.name)
      return true
    } catch (e) {
      set({ error: errorMessage(e, 'Could not save the profile') })
      return false
    } finally {
      set({ busy: false })
    }
  },

  removeProfile: async (name) => {
    set({ busy: true, error: null })
    try {
      await api.deleteWatermarkProfile(name)
      if (get().profile === name) get().setProfile('')
      await get().fetchProviders()
    } catch (e) {
      set({ error: errorMessage(e, 'Could not remove the profile') })
    } finally {
      set({ busy: false })
    }
  },
}))

/** Fields to add to a check request; empty when nothing is switched on. */
export function watermarkRequestValues() {
  const s = useWatermarkStore.getState()
  const out = {}
  if (s.profile) out.watermark_profile = s.profile
  if (s.provenanceMetadata) out.provenance_metadata = true
  if (s.chatbotTraces) out.chatbot_traces = true
  if (s.openaiProvenance) {
    out.openai_provenance = true
    const key = useKeyStore.getState().getKey(OPENAI_PROVENANCE_KEY)
    if (key) out.openai_provenance_api_key = key
  }
  return out
}
