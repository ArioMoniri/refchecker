import { describe, it, expect, beforeEach, vi } from 'vitest'

const mockGet = vi.fn()
const mockSave = vi.fn()
const mockDelete = vi.fn(() => Promise.resolve({ data: {} }))

vi.mock('../utils/api', () => ({
  getWatermarkProviders: (...a) => mockGet(...a),
  saveWatermarkProfile: (...a) => mockSave(...a),
  deleteWatermarkProfile: (...a) => mockDelete(...a),
}))

const ROSTER = {
  providers: [
    { key: 'synthid-keyed', label: 'SynthID-Text (your own keys)', available: true },
  ],
  profiles: [{ name: 'lab', tokenizer: 'org/model', depth: 30, ngram_len: 5 }],
  disclaimer: 'Advisory.',
}

let useWatermarkStore
let watermarkRequestValues

beforeEach(async () => {
  vi.resetModules()
  localStorage.clear()
  mockGet.mockReset().mockResolvedValue({ data: ROSTER })
  mockSave.mockReset()
  mockDelete.mockClear()
  ;({ useWatermarkStore, watermarkRequestValues } = await import('./useWatermarkStore'))
})

describe('useWatermarkStore', () => {
  it('sends nothing with a check until something is switched on', () => {
    expect(watermarkRequestValues()).toEqual({})
  })

  it('adds the chosen profile name and the metadata flag to check requests', () => {
    useWatermarkStore.getState().setProfile('lab')
    useWatermarkStore.getState().setProvenanceMetadata(true)
    expect(watermarkRequestValues()).toEqual({ watermark_profile: 'lab', provenance_metadata: true })
  })

  it('sends the picture agreement and its own key only when switched on', async () => {
    const { useKeyStore } = await import('./useKeyStore')
    const store = useWatermarkStore.getState()
    useKeyStore.getState().setKey('openai_provenance', 'sk-pictures')
    store.setChatbotTraces(true)
    expect(watermarkRequestValues()).toEqual({ chatbot_traces: true })
    store.setOpenaiProvenance(true)
    expect(watermarkRequestValues()).toEqual({
      chatbot_traces: true, openai_provenance: true, openai_provenance_api_key: 'sk-pictures' })
  })

  it('remembers the choice across reloads but never stores keys', () => {
    useWatermarkStore.getState().setProfile('lab')
    expect(localStorage.setItem).toHaveBeenLastCalledWith(
      'refchecker-watermark', JSON.stringify({
        profile: 'lab', provenanceMetadata: false, chatbotTraces: false, openaiProvenance: false }))
  })

  it('loads the roster and clears a selected profile that no longer exists', async () => {
    useWatermarkStore.getState().setProfile('gone')
    await useWatermarkStore.getState().fetchProviders()
    const s = useWatermarkStore.getState()
    expect(s.providers).toHaveLength(1)
    expect(s.profiles[0].name).toBe('lab')
    expect(s.profile).toBe('')
  })

  it('rejects invalid JSON without calling the server', async () => {
    const ok = await useWatermarkStore.getState().saveProfile('{not json')
    expect(ok).toBe(false)
    expect(mockSave).not.toHaveBeenCalled()
    expect(useWatermarkStore.getState().error).toMatch(/valid JSON/)
  })

  it('saves a profile, refreshes the roster and selects it', async () => {
    mockSave.mockResolvedValue({ data: { profile: { name: 'lab' } } })
    const ok = await useWatermarkStore.getState().saveProfile('{"name":"lab","tokenizer":"org/model","keys":[1,2],"ngram_len":5}')
    expect(ok).toBe(true)
    expect(mockSave).toHaveBeenCalledWith({ name: 'lab', tokenizer: 'org/model', keys: [1, 2], ngram_len: 5 })
    expect(useWatermarkStore.getState().profile).toBe('lab')
  })

  it("shows the server's reason when a profile is refused", async () => {
    mockSave.mockRejectedValue({ response: { data: { detail: 'keys must be a list of integers' } } })
    const ok = await useWatermarkStore.getState().saveProfile('{"name":"x"}')
    expect(ok).toBe(false)
    expect(useWatermarkStore.getState().error).toBe('keys must be a list of integers')
  })

  it('deselects a profile when it is removed', async () => {
    useWatermarkStore.getState().setProfile('lab')
    mockGet.mockResolvedValue({ data: { ...ROSTER, profiles: [] } })
    await useWatermarkStore.getState().removeProfile('lab')
    expect(mockDelete).toHaveBeenCalledWith('lab')
    expect(useWatermarkStore.getState().profile).toBe('')
  })
})
