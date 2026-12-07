import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

const mockGet = vi.fn()
const mockSave = vi.fn()

vi.mock('../../utils/api', () => ({
  getWatermarkProviders: (...a) => mockGet(...a),
  saveWatermarkProfile: (...a) => mockSave(...a),
  deleteWatermarkProfile: vi.fn(() => Promise.resolve({ data: {} })),
}))

const REASON = 'requires vendor-approved access — not publicly available'
const ROSTER = {
  providers: [
    { key: 'synthid-keyed', label: 'SynthID-Text (your own keys)', available: true },
    { key: 'google-synthid', label: 'Google SynthID Detector (Gemini text)', available: false, reason: REASON },
    { key: 'anthropic', label: 'Anthropic (Claude text)', available: false, reason: REASON },
    { key: 'openai', label: 'OpenAI (ChatGPT text)', available: false, reason: REASON },
  ],
  profiles: [{ name: 'lab', tokenizer: 'org/model', depth: 30, ngram_len: 5 }],
}

let WatermarkSettings
let useWatermarkStore

beforeEach(async () => {
  vi.resetModules()
  localStorage.clear()
  mockGet.mockReset().mockResolvedValue({ data: ROSTER })
  mockSave.mockReset()
  ;({ useWatermarkStore } = await import('../../stores/useWatermarkStore'))
  ;({ default: WatermarkSettings } = await import('./WatermarkSettings'))
})

describe('WatermarkSettings', () => {
  it('states plainly what cannot be checked', async () => {
    render(<WatermarkSettings />)
    expect(screen.getByText(/text from Gemini, Claude, ChatGPT or other hosted models/)).toBeInTheDocument()
    expect(screen.getByText(/never means a text was written by a person/)).toBeInTheDocument()
    await waitFor(() => expect(mockGet).toHaveBeenCalled())
  })

  it('lists the three vendor detectors as disabled with the reason', async () => {
    render(<WatermarkSettings />)
    for (const label of ['Google SynthID Detector (Gemini text)', 'Anthropic (Claude text)', 'OpenAI (ChatGPT text)']) {
      const box = await screen.findByLabelText(label)
      expect(box).toBeDisabled()
      expect(box).not.toBeChecked()
    }
    expect(screen.getAllByText(new RegExp(REASON))).toHaveLength(3)
  })

  it('is off by default and selects a stored profile', async () => {
    render(<WatermarkSettings />)
    const select = screen.getByLabelText('SynthID-Text key profile')
    expect(select.value).toBe('')
    await screen.findByText(/lab — org\/model/)
    fireEvent.change(select, { target: { value: 'lab' } })
    expect(useWatermarkStore.getState().profile).toBe('lab')
  })

  it('toggles the PDF metadata read and says it is removable', () => {
    render(<WatermarkSettings />)
    expect(screen.getByText(/easily removed or forged/)).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Read PDF provenance metadata'))
    expect(useWatermarkStore.getState().provenanceMetadata).toBe(true)
  })

  it('saves a pasted profile', async () => {
    mockSave.mockResolvedValue({ data: { profile: { name: 'lab' } } })
    render(<WatermarkSettings />)
    fireEvent.click(screen.getByText('Add a key profile'))
    fireEvent.change(screen.getByLabelText('Key profile JSON'), { target: { value: '{"name":"lab","tokenizer":"org/model","keys":[1],"ngram_len":5}' } })
    fireEvent.click(screen.getByText('Save profile'))
    await waitFor(() => expect(mockSave).toHaveBeenCalledWith({ name: 'lab', tokenizer: 'org/model', keys: [1], ngram_len: 5 }))
    await waitFor(() => expect(screen.queryByLabelText('Key profile JSON')).toBeNull())
  })

  it('hides profile management from non-admins', () => {
    render(<WatermarkSettings canManage={false} />)
    expect(screen.queryByText('Add a key profile')).toBeNull()
  })
})
