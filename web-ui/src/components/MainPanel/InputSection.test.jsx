import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import InputSection from './InputSection'
import { useResearchStore } from '../../stores/useResearchStore'

const mocks = vi.hoisted(() => ({
  startBatchCheck: vi.fn(),
  startResearchRun: vi.fn(),
  postCheck: vi.fn(),
  startCheck: vi.fn(),
  cancelCheckStore: vi.fn(),
  reset: vi.fn(),
  setError: vi.fn(),
  fetchHistory: vi.fn(),
  clearSelection: vi.fn(),
  selectCheck: vi.fn(),
  addToHistory: vi.fn(),
  registerSession: vi.fn(),
  getSelectedConfig: vi.fn(),
  getSelectedExtractionConfig: vi.fn(),
  getSelectedHallucinationConfig: vi.fn(),
  getKey: vi.fn(),
  logger: {
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
    debug: vi.fn(),
  },
}))

vi.mock('../../utils/api', () => ({
  startBatchCheck: mocks.startBatchCheck,
  startResearchRun: mocks.startResearchRun,
  startBatchFileCheck: vi.fn(),
  startCheck: mocks.postCheck,
  cancelCheck: vi.fn(),
}))

vi.mock('../../utils/logger', () => ({
  logger: mocks.logger,
}))

vi.mock('../../stores/useCheckStore', () => {
  const useCheckStore = () => ({
    status: 'idle',
    startCheck: mocks.startCheck,
    reset: mocks.reset,
    cancelCheck: mocks.cancelCheckStore,
    setError: mocks.setError,
    activeSessions: ['another-run'],
  })

  useCheckStore.getState = () => ({
    registerSession: mocks.registerSession,
    sessionId: null,
  })

  return { useCheckStore }
})

vi.mock('../../stores/useConfigStore', () => {
  const state = () => ({
    getSelectedConfig: mocks.getSelectedConfig,
    getSelectedExtractionConfig: mocks.getSelectedExtractionConfig,
    getSelectedHallucinationConfig: mocks.getSelectedHallucinationConfig,
  })
  const useConfigStore = () => state()
  useConfigStore.getState = state
  return { useConfigStore }
})

vi.mock('../../stores/useHistoryStore', () => {
  const useHistoryStore = () => ({
    fetchHistory: mocks.fetchHistory,
    clearSelection: mocks.clearSelection,
    selectCheck: mocks.selectCheck,
  })

  useHistoryStore.getState = () => ({
    addToHistory: mocks.addToHistory,
    selectedCheckId: -1,
  })

  return { useHistoryStore }
})

vi.mock('../../stores/useKeyStore', () => {
  const useKeyStore = () => ({})

  useKeyStore.getState = () => ({
    getKey: mocks.getKey,
  })

  return { useKeyStore }
})

vi.mock('../../hooks/useFileUpload', () => ({
  useFileUpload: () => ({
    file: null,
    isDragging: false,
    error: null,
    handleDragEnter: vi.fn(),
    handleDragLeave: vi.fn(),
    handleDragOver: vi.fn(),
    handleDrop: vi.fn(),
    handleInputChange: vi.fn(),
    clearFile: vi.fn(),
  }),
}))

describe('InputSection bulk mode', () => {
  beforeEach(() => {
    vi.clearAllMocks()

    mocks.getSelectedConfig.mockReturnValue({
      id: 7,
      provider: 'anthropic',
      model: 'claude-4',
      name: 'Hosted Claude',
    })
    mocks.getSelectedExtractionConfig.mockReturnValue({
      id: 7,
      provider: 'anthropic',
      model: 'claude-4',
      name: 'Hosted Claude',
    })
    mocks.getSelectedHallucinationConfig.mockReturnValue({
      id: 8,
      provider: 'google',
      model: 'gemini-2.5-flash',
      name: 'Hosted Gemini',
    })
    mocks.getKey.mockImplementation((provider) => {
      if (provider === 'anthropic') return 'llm-key'
      if (provider === 'google') return 'hallucination-key'
      if (provider === 'semantic_scholar') return 'ss-key'
      if (provider === 'paperclip') return 'paperclip-key'
      return null
    })
    mocks.startBatchCheck.mockResolvedValue({
      data: {
        batch_id: 'batch-1',
        batch_label: '2401.12345',
        checks: [
          {
            session_id: 'session-1',
            check_id: 42,
            source: '2401.12345',
          },
        ],
      },
    })
  })

  it('forwards browser-stored keys when starting a bulk URL batch', async () => {
    render(<InputSection />)

    fireEvent.click(screen.getByRole('button', { name: 'Bulk' }))
    fireEvent.change(screen.getByPlaceholderText(/Enter one URL or ArXiv ID per line/i), {
      target: { value: '2401.12345' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Check 1 paper' }))

    await waitFor(() => {
      expect(mocks.startBatchCheck).toHaveBeenCalledWith({
        urls: ['2401.12345'],
        batch_label: '2401.12345',
        llm_config_id: 7,
        llm_provider: 'anthropic',
        llm_model: 'claude-4',
        hallucination_config_id: 8,
        hallucination_provider: 'google',
        hallucination_model: 'gemini-2.5-flash',
        use_llm: true,
        api_key: 'llm-key',
        hallucination_api_key: 'hallucination-key',
        semantic_scholar_api_key: 'ss-key',
        paperclip_api_key: 'paperclip-key',
      })
    })

    expect(mocks.clearSelection).toHaveBeenCalledTimes(1)
    expect(mocks.registerSession).toHaveBeenCalledWith('session-1', 42)
    expect(mocks.addToHistory).toHaveBeenCalledWith(expect.objectContaining({
      id: 42,
      paper_source: '2401.12345',
      llm_provider: 'anthropic',
      llm_model: 'claude-4',
      hallucination_provider: 'google',
      hallucination_model: 'gemini-2.5-flash',
      batch_id: 'batch-1',
      batch_label: '2401.12345',
    }))
    expect(mocks.selectCheck).toHaveBeenCalledWith(42)
    expect(mocks.startCheck).toHaveBeenCalledWith('session-1', 42, '2401.12345', 'url', null)
  })

  it('isolates LiteLLM configuration keys from the legacy provider-wide key', async () => {
    mocks.getSelectedExtractionConfig.mockReturnValue({
      id: 7, provider: 'litellm', model: 'anthropic/claude-sonnet-4-6',
    })
    mocks.getSelectedHallucinationConfig.mockReturnValue({
      id: 8, provider: 'litellm', model: 'openai/gpt-4.1',
    })
    mocks.getKey.mockImplementation(key => {
      if (key === 'litellm') return 'unrelated-key'
      if (key === 'llm:8') return 'config-specific-key'
      return null
    })
    render(<InputSection />)
    fireEvent.click(screen.getByRole('button', { name: 'Bulk' }))
    fireEvent.change(screen.getByPlaceholderText(/Enter one URL or ArXiv ID per line/i), {
      target: { value: '2401.12345' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Check 1 paper' }))

    await waitFor(() => {
      expect(mocks.startBatchCheck).toHaveBeenCalledWith(expect.objectContaining({
        api_key: null,
        hallucination_api_key: 'config-specific-key',
      }))
    })
  })

  it('starts a research export from the batch form with the same keys as a batch', async () => {
    const runId = 'f'.repeat(32)
    mocks.startResearchRun.mockResolvedValue({ data: { run_id: runId, status: 'queued' } })
    useResearchStore.setState({ isOpen: false, selectedRunId: null })
    render(<InputSection />)
    fireEvent.click(screen.getByRole('button', { name: 'Bulk' }))
    fireEvent.change(screen.getByPlaceholderText(/Enter one URL or ArXiv ID per line/i), {
      target: { value: '2401.12345\ndoi:10.1/x' },
    })
    fireEvent.click(screen.getByTestId('research-export-toggle'))
    // The pasted list carries over; the plain batch button is replaced.
    expect(await screen.findByLabelText('Paper list')).toHaveValue('2401.12345\ndoi:10.1/x')
    expect(screen.queryByRole('button', { name: /Check 2 papers/ })).not.toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /Start research export \(2 papers\)/ }))
    await waitFor(() => expect(mocks.startResearchRun).toHaveBeenCalled())
    const body = mocks.startResearchRun.mock.calls[0][0]
    expect(body.get('identifiers')).toBe('2401.12345\ndoi:10.1/x')
    expect(body.get('llm_config_id')).toBe('7')
    expect(body.get('llm_provider')).toBe('anthropic')
    expect(body.get('api_key')).toBe('llm-key')
    expect(body.get('hallucination_provider')).toBe('google')
    expect(body.get('hallucination_api_key')).toBe('hallucination-key')
    expect(body.get('semantic_scholar_api_key')).toBe('ss-key')
    await waitFor(() => expect(useResearchStore.getState()).toMatchObject({ isOpen: true, selectedRunId: runId }))
    expect(mocks.startBatchCheck).not.toHaveBeenCalled()
  })
})

describe('InputSection mode tabs — hover state', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.getSelectedConfig.mockReturnValue(null)
    mocks.getSelectedExtractionConfig.mockReturnValue(null)
    mocks.getSelectedHallucinationConfig.mockReturnValue(null)
    mocks.getKey.mockReturnValue(null)
  })

  // Regression: hover used to be painted from JavaScript, and a tab that was
  // clicked while hovered kept the hover fill for good. Hover is now CSS only,
  // so the selected state is the only thing a tab carries.
  it('leaves nothing behind on a tab that was hovered, selected and deselected', () => {
    render(<InputSection />)

    const fileTab = screen.getByRole('button', { name: 'Upload file' })
    const urlTab = screen.getByRole('button', { name: 'URL / ArXiv ID' })
    const resting = fileTab.outerHTML

    fireEvent.mouseEnter(fileTab)
    expect(fileTab.outerHTML).toBe(resting)
    fireEvent.click(fileTab)
    expect(fileTab).toHaveAttribute('aria-pressed', 'true')
    expect(urlTab).toHaveAttribute('aria-pressed', 'false')
    fireEvent.mouseLeave(fileTab)

    fireEvent.click(urlTab)
    expect(fileTab.outerHTML).toBe(resting)
  })
})

describe('InputSection when a check cannot start', () => {
  beforeEach(() => vi.clearAllMocks())

  const submit = (value) => {
    render(<InputSection />)
    const field = screen.getByRole('textbox', { name: 'URL or ArXiv ID' })
    fireEvent.change(field, { target: { value } })
    fireEvent.click(screen.getByRole('button', { name: /check references/i }))
    return field
  }

  it("keeps the form and what was typed, says the server's reason, and returns focus", async () => {
    const reason = 'Enter an HTTP(S) paper URL or valid arXiv ID; paper-title search is not supported.'
    mocks.postCheck.mockRejectedValue({ message: 'Request failed', response: { status: 400, data: { detail: reason } } })
    const field = submit('hello world')

    expect(await screen.findByRole('alert')).toHaveTextContent(reason)
    expect(field).toHaveValue('hello world')
    await waitFor(() => expect(field).toHaveFocus())
    expect(field).toHaveAccessibleDescription(expect.stringContaining(reason))
    // The page still has its selection, so it does not go blank.
    expect(mocks.clearSelection).not.toHaveBeenCalled()
    expect(mocks.setError).not.toHaveBeenCalled()
  })

  it('explains a slow start while other checks run', async () => {
    vi.useFakeTimers()
    try {
      mocks.postCheck.mockReturnValue(new Promise(() => {}))
      submit('https://example.org/paper.pdf')
      expect(screen.queryByText(/Starting the check/)).toBeNull()
      await act(async () => { vi.advanceTimersByTime(2100) })
      expect(screen.getByText(/Starting the check\. Other checks are still running/)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })
})
