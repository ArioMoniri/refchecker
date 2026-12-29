import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ResearchPanel from './ResearchPanel'
import { useResearchStore } from '../../stores/useResearchStore'

const mocks = vi.hoisted(() => ({
  listResearchRuns: vi.fn(),
  getResearchRun: vi.fn(),
}))

vi.mock('../../utils/api', () => ({
  listResearchRuns: mocks.listResearchRuns,
  getResearchRun: mocks.getResearchRun,
  startResearchRun: vi.fn(),
  uploadBenchmark: vi.fn(),
  scoreValidationUpload: vi.fn(),
}))
vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: () => ({ connect: vi.fn(), disconnect: vi.fn(), send: vi.fn() }),
}))

const run = (id, extra = {}) => ({
  run_id: id.repeat(32), kind: 'research', label: `Run ${id}`, status: 'completed', created_at: 1765000000, ...extra,
})

describe('ResearchPanel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    act(() => useResearchStore.setState({ isOpen: false, tab: 'research', selectedRunId: null }))
    mocks.listResearchRuns.mockImplementation((kind) => Promise.resolve({
      data: { runs: kind === 'benchmark' ? [run('e', { kind: 'benchmark', label: 'Bench' })] : [run('a'), run('d', { status: 'running', progress: { completed: 1, total: 4 } })] },
    }))
    mocks.getResearchRun.mockResolvedValue({ data: { ...run('a'), files: [], options: {} } })
  })

  it('stays closed until opened, then lists the user\'s runs', async () => {
    const { container } = render(<ResearchPanel />)
    expect(container).toBeEmptyDOMElement()
    act(() => useResearchStore.getState().open('research'))
    expect(await screen.findByText('Run a')).toBeInTheDocument()
    expect(screen.getByText('1/4')).toBeInTheDocument()
    expect(mocks.listResearchRuns).toHaveBeenCalledWith('research')
    // New-run form + standalone scoring are shown when nothing is selected.
    expect(screen.getByTestId('research-run-form')).toBeInTheDocument()
    expect(screen.getByText('Score rater sheets')).toBeInTheDocument()
  })

  it('opens a run, switches to the benchmark tab and closes with Escape', async () => {
    render(<ResearchPanel />)
    act(() => useResearchStore.getState().open('research'))
    fireEvent.click(await screen.findByText('Run a'))
    await waitFor(() => expect(mocks.getResearchRun).toHaveBeenCalledWith('a'.repeat(32)))
    expect(await screen.findByTestId('research-run-view')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: 'Benchmark' }))
    expect(await screen.findByText('Bench')).toBeInTheDocument()
    expect(mocks.listResearchRuns).toHaveBeenCalledWith('benchmark')
    expect(screen.getByText('New benchmark', { selector: 'h3' })).toBeInTheDocument()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(useResearchStore.getState().isOpen).toBe(false)
  })

  it('gives a run the same status in the list as on its page', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: { ...run('d', { status: 'cancelled' }), files: [], options: {} } })
    render(<ResearchPanel />)
    act(() => useResearchStore.getState().open('research'))
    fireEvent.click(await screen.findByText('Run d'))
    await screen.findByTestId('research-run-view')
    expect(screen.queryByText('Running')).toBeNull()
    expect(screen.getAllByText('Stopped')).toHaveLength(2)
  })
})
