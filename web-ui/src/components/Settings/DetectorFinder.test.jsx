import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'

// Hugging Face search + "add by id" for AI-text detectors. The api module is
// fully mocked — no network.

const mockSearch = vi.fn()
const mockAdd = vi.fn()
const mockGetDetectors = vi.fn()
const mockInstall = vi.fn(() => Promise.resolve({ data: { state: 'error', message: 'stop here' } }))

vi.mock('../../utils/api', () => ({
  getAIDetectionModelStatus: vi.fn(() => Promise.resolve({ data: {} })),
  downloadAIDetectionModel: vi.fn(() => Promise.resolve({ data: {} })),
  deleteAIDetectionModel: vi.fn(() => Promise.resolve({ data: {} })),
  getAIDetectionRuntimeStatus: vi.fn(() => Promise.resolve({ data: {} })),
  installAIDetectionRuntime: vi.fn(() => Promise.resolve({ data: {} })),
  getAIDetectionDiagnostics: vi.fn(() => Promise.resolve({ data: {} })),
  getDetectors: (...a) => mockGetDetectors(...a),
  installDetector: (...a) => mockInstall(...a),
  removeDetector: vi.fn(() => Promise.resolve({ data: {} })),
  searchDetectors: (...a) => mockSearch(...a),
  addCustomDetector: (...a) => mockAdd(...a),
}))

import DetectorFinder from './DetectorFinder'
import { useAiDetectionStore, apiErrorMessage } from '../../stores/useAiDetectionStore'

beforeEach(() => {
  vi.clearAllMocks()
  useAiDetectionStore.setState({
    detectors: [], hubResults: null, hubBusy: false, hubError: null,
    addBusy: false, addError: null, detectorBusy: {}, detectorError: {},
  })
  mockGetDetectors.mockResolvedValue({ data: { detectors: [] } })
})

describe('DetectorFinder', () => {
  it('searches the Hub and lists candidates with their metadata', async () => {
    mockSearch.mockResolvedValue({
      data: {
        results: [
          { repo: 'acme/detector', key: 'hf:acme/detector', downloads: 1200, license: 'mit', gated: true, last_modified: '2026-05-01T00:00:00Z' },
        ],
      },
    })
    render(<DetectorFinder />)
    fireEvent.change(screen.getByLabelText('Search Hugging Face for detectors'), { target: { value: 'ai detector' } })
    fireEvent.click(screen.getByRole('button', { name: 'Search' }))
    await waitFor(() => expect(screen.getByText('acme/detector')).toBeInTheDocument())
    expect(mockSearch).toHaveBeenCalledWith('ai detector')
    expect(screen.getByText(/1200 downloads · mit · gated · updated 2026-05-01/)).toBeInTheDocument()
  })

  it('adds a model by id, passing the AI class index, then starts its install', async () => {
    mockAdd.mockResolvedValue({ data: { key: 'hf:acme/detector' } })
    render(<DetectorFinder />)
    fireEvent.change(screen.getByLabelText('Hugging Face model id'), { target: { value: 'acme/detector' } })
    fireEvent.change(screen.getByLabelText('Index of the AI class'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add by id' }))
    await waitFor(() => expect(mockInstall).toHaveBeenCalledWith('hf:acme/detector'))
    expect(mockAdd).toHaveBeenCalledWith({ spec: 'acme/detector', aiIndex: 1, humanIndex: null })
    expect(screen.getByText(/Added hf:acme\/detector/)).toBeInTheDocument()
  })

  it('shows the backend reason when a model cannot be added', async () => {
    mockAdd.mockRejectedValue({
      response: { data: { detail: { code: 'needs_remote_code', message: 'This model needs custom Python from its repo.' } } },
    })
    render(<DetectorFinder />)
    fireEvent.change(screen.getByLabelText('Hugging Face model id'), { target: { value: 'acme/custom' } })
    fireEvent.click(screen.getByRole('button', { name: 'Add by id' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('This model needs custom Python from its repo.'))
    expect(mockInstall).not.toHaveBeenCalled()
  })

  it('marks a result that is already in the registry instead of offering Add', async () => {
    useAiDetectionStore.setState({ detectors: [{ key: 'hf:acme/detector', installed: true }] })
    mockSearch.mockResolvedValue({ data: { results: [{ repo: 'acme/detector', key: 'hf:acme/detector' }] } })
    render(<DetectorFinder />)
    fireEvent.change(screen.getByLabelText('Search Hugging Face for detectors'), { target: { value: 'x' } })
    fireEvent.click(screen.getByRole('button', { name: 'Search' }))
    await waitFor(() => expect(screen.getByText('Added')).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: 'Add' })).toBeNull()
  })
})

describe('apiErrorMessage', () => {
  it('reads both structured and plain error details', () => {
    expect(apiErrorMessage({ response: { data: { detail: { code: 'gated', message: 'Gated.' } } } })).toBe('Gated.')
    expect(apiErrorMessage({ response: { data: { detail: 'Plain' } } })).toBe('Plain')
    expect(apiErrorMessage({ message: 'Network Error' })).toBe('Network Error')
  })
})
