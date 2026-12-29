import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

const mockGet = vi.fn()
const mockSave = vi.fn()

vi.mock('../../utils/api', () => ({
  getWatermarkProviders: (...a) => mockGet(...a),
  saveWatermarkProfile: (...a) => mockSave(...a),
  deleteWatermarkProfile: vi.fn(() => Promise.resolve({ data: {} })),
}))

const ROSTER = {
  providers: [
    { key: 'synthid-keyed', label: 'SynthID-Text (your own keys)', available: true },
  ],
  cannot_check: [{ key: 'claude-text', label: 'Claude’s text watermark', reason: 'Only Anthropic can read it.', link: 'https://example.org/ask', link_label: 'Request access' }],
  c2pa_library: true,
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
  it('states plainly what cannot be checked, why, and where to ask', async () => {
    render(<WatermarkSettings />)
    expect(screen.getByText(/never means a text was written by a person/)).toBeInTheDocument()
    expect(await screen.findByText(/Only Anthropic can read it/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Request access' })).toHaveAttribute('href', 'https://example.org/ask')
  })

  it('switches the search for leftover chatbot text', () => {
    render(<WatermarkSettings />)
    fireEvent.click(screen.getByLabelText('Find leftover chatbot text'))
    expect(useWatermarkStore.getState().chatbotTraces).toBe(true)
  })

  it('says what is sent to OpenAI, and that the check waits for a key', () => {
    render(<WatermarkSettings />)
    expect(screen.getByText(/are sent to OpenAI/)).toBeInTheDocument()
    expect(screen.getByText(/The text is never sent/)).toBeInTheDocument()
    expect(screen.queryByLabelText('OpenAI API key for the picture check')).toBeNull()
    fireEvent.click(screen.getByLabelText('Ask OpenAI about the pictures'))
    expect(screen.getByText(/does not run until a key is saved/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('OpenAI API key for the picture check'), { target: { value: 'sk-test' } })
    fireEvent.click(screen.getByText('Save key'))
    expect(screen.queryByText(/does not run until a key is saved/)).toBeNull()
  })

  it('says when signatures cannot be validated on this server', async () => {
    mockGet.mockResolvedValue({ data: { ...ROSTER, c2pa_library: false } })
    render(<WatermarkSettings />)
    expect(await screen.findByText(/pip install c2pa-python/)).toBeInTheDocument()
  })

  it('offers no disabled placeholder controls', async () => {
    render(<WatermarkSettings />)
    await waitFor(() => expect(mockGet).toHaveBeenCalled())
    await screen.findByText(/lab — org\/model/)
    expect(screen.queryByText('Not available')).toBeNull()
    for (const box of screen.queryAllByRole('checkbox')) expect(box).not.toBeDisabled()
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
    expect(screen.getByText(/easily removed, so this is context/)).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Check the PDF’s origin notes'))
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
