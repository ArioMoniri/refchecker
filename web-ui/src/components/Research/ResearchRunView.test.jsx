import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ResearchRunView from './ResearchRunView'

const RUN_ID = 'b'.repeat(32)

const mocks = vi.hoisted(() => ({
  getResearchRun: vi.fn(),
  cancelResearchRun: vi.fn(),
  deleteResearchRun: vi.fn(),
  resumeResearchRun: vi.fn(),
  downloadResearchFile: vi.fn(),
  makeValidationSample: vi.fn(),
  scoreRunValidation: vi.fn(),
  scoreValidationUpload: vi.fn(),
  downloadBlob: vi.fn(),
  ws: { handlers: null, connect: vi.fn(), disconnect: vi.fn() },
}))

vi.mock('../../utils/api', () => ({
  getResearchRun: mocks.getResearchRun,
  cancelResearchRun: mocks.cancelResearchRun,
  deleteResearchRun: mocks.deleteResearchRun,
  resumeResearchRun: mocks.resumeResearchRun,
  downloadResearchFile: mocks.downloadResearchFile,
  makeValidationSample: mocks.makeValidationSample,
  scoreRunValidation: mocks.scoreRunValidation,
  scoreValidationUpload: mocks.scoreValidationUpload,
}))
vi.mock('../../utils/download', async (importOriginal) => ({
  ...(await importOriginal()),
  downloadBlob: mocks.downloadBlob,
}))
vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: (_sessionId, handlers) => {
    mocks.ws.handlers = handlers
    return { connect: mocks.ws.connect, disconnect: mocks.ws.disconnect, send: vi.fn() }
  },
}))
vi.mock('../../utils/llmRequestFields', async (importOriginal) => ({
  ...(await importOriginal()),
  collectLlmRequestFields: () => ({ fields: { use_llm: true, api_key: 'mine', semantic_scholar_api_key: null } }),
}))

const NOTE = 'Flags are candidates for manual review, not findings. Confirm each one by hand.'

const completedRun = {
  run_id: RUN_ID,
  session_id: RUN_ID,
  kind: 'research',
  label: 'Pilot',
  status: 'completed',
  created_at: 1765000000,
  options: { no_llm: true, seed: 5 },
  progress: { completed: 3, total: 3, failed: 0, no_references: 1, references: 12 },
  files: [
    { name: 'references.csv', size: 2048 },
    { name: 'references.jsonl', size: 4096 },
    { name: 'summary.json', size: 512 },
  ],
  summary: {
    overall: {
      papers_total: 3, papers_ok: 2, papers_failed: 0, papers_no_references: 1,
      references_all: 12, references_academic_like: 10, verified: 8, not_found: 3,
      indeterminate: 1, not_checked: 0, with_metadata_errors: 2, flagged_all: 3,
      flagged_academic_like: 2, flag_rate_all_references: 0.25, flag_rate_academic_like: 0.2,
      papers_with_ge1_flag: 1, papers_with_ge2_flags: 1, papers_with_ge4_flags: 0,
    },
    by_venue_year: [],
  },
  validation_result: null,
  note: NOTE,
  command_line: ['--paper-list', 'papers.txt', '--research-export', 'run', '--no-llm', '--seed', '5'],
}

describe('ResearchRunView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.ws.handlers = null
  })

  it('shows the summary, the note and downloads every file', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: completedRun })
    const blob = new Blob(['a,b'])
    mocks.downloadResearchFile.mockResolvedValue({
      data: blob,
      headers: { 'content-disposition': 'attachment; filename="Pilot.references.csv"' },
    })
    render(<ResearchRunView runId={RUN_ID} />)

    expect(await screen.findByText('Pilot')).toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
    expect(screen.getByText('2 / 3')).toBeInTheDocument()
    expect(screen.getByText('25.0% of all references')).toBeInTheDocument()
    expect(screen.getByText(/academic-refchecker --paper-list papers.txt/)).toBeInTheDocument()

    fireEvent.click(screen.getByTitle('Download references.csv'))
    await waitFor(() => expect(mocks.downloadBlob).toHaveBeenCalledWith(blob, 'Pilot.references.csv'))
    expect(mocks.downloadResearchFile).toHaveBeenCalledWith(RUN_ID, 'references.csv')
    expect(screen.getByTitle('Download references.jsonl')).toBeInTheDocument()
    expect(screen.getByTitle('Download summary.json')).toBeInTheDocument()
  })

  it('says what the run could not look at', async () => {
    const withGaps = (gaps) => ({ data: { ...completedRun, summary: { ...completedRun.summary, overall: { ...completedRun.summary.overall, ...gaps } } } })
    mocks.getResearchRun.mockResolvedValue(withGaps({ papers_failed: 1, papers_source_unavailable: 1, not_checked: 3 }))
    const { unmount } = render(<ResearchRunView runId={RUN_ID} />)
    expect(await screen.findByText(/reference lists of 1 paper could not be fetched/)).toBeInTheDocument()
    expect(screen.getByText(/3 of 12 references \(25.0%\) were never looked up/)).toBeInTheDocument()
    unmount()

    mocks.getResearchRun.mockResolvedValue(withGaps({}))
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    expect(screen.queryByText(/could not be fetched|never looked up/)).toBeNull()
  })

  it('hides the findings of a progress-only run until they are asked for', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, summary: null, findings_hidden: true } })
    render(<ResearchRunView runId={RUN_ID} />)
    expect(await screen.findByText('Findings are hidden')).toBeInTheDocument()
    expect(screen.queryByText(/Flagged$/)).toBeNull()
    expect(screen.getByTitle('Download references.csv')).toBeInTheDocument()
    expect(mocks.getResearchRun).toHaveBeenCalledWith(RUN_ID)

    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, findings_hidden: false } })
    fireEvent.click(screen.getByRole('button', { name: 'Show findings' }))
    expect(await screen.findByText('25.0% of all references')).toBeInTheDocument()
    expect(mocks.getResearchRun).toHaveBeenLastCalledWith(RUN_ID, true)
    expect(screen.queryByText('Findings are hidden')).toBeNull()
  })

  it('streams progress over the WebSocket and can be stopped', async () => {
    mocks.getResearchRun.mockResolvedValue({
      data: { ...completedRun, status: 'running', summary: null, files: [], progress: { completed: 0, total: 3 } },
    })
    mocks.cancelResearchRun.mockResolvedValue({ data: {} })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    await waitFor(() => expect(mocks.ws.connect).toHaveBeenCalled())

    act(() => {
      mocks.ws.handlers.onMessage({
        type: 'run_progress', run_id: RUN_ID,
        progress: { completed: 2, total: 3, failed: 1, references: 9, references_known: 41, rate_limited: 2, no_references: 0, eta_seconds: 30 },
      })
    })
    expect(screen.getByText(/9 of 41 known references .* 2 requests rate-limited/)).toBeInTheDocument()
    expect(screen.getByText('2 / 3 (67%)')).toBeInTheDocument()
    expect(screen.getByText(/about 30s left/)).toBeInTheDocument()
    // Messages for another session are ignored.
    act(() => {
      mocks.ws.handlers.onMessage({ type: 'run_progress', run_id: 'other', progress: { completed: 3, total: 3 } })
    })
    expect(screen.getByText('2 / 3 (67%)')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(mocks.cancelResearchRun).toHaveBeenCalledWith(RUN_ID))

    mocks.getResearchRun.mockResolvedValue({ data: completedRun })
    act(() => {
      mocks.ws.handlers.onMessage({ type: 'run_finished', run_id: RUN_ID, status: 'completed' })
    })
    expect(await screen.findByTitle('Download references.csv')).toBeInTheDocument()
  })

  it('sends validation strata, a split column and citing-paper masking', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: completedRun })
    mocks.makeValidationSample.mockResolvedValue({
      data: { ...completedRun, validation: { frame: { sampled: { flagged: 4, metadata_discrepancy: 2 } } } },
    })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    fireEvent.change(screen.getByLabelText(/Strata/), { target: { value: ' flagged=4,metadata_discrepancy=2 ' } })
    fireEvent.change(screen.getByLabelText(/Split strata by column/), { target: { value: 'period' } })
    fireEvent.click(screen.getByLabelText(/Hide the citing paper/))
    fireEvent.click(screen.getByRole('button', { name: 'Make validation sheet' }))
    await waitFor(() => expect(mocks.makeValidationSample).toHaveBeenCalledWith(RUN_ID, expect.objectContaining({
      strata: 'flagged=4,metadata_discrepancy=2', by: 'period', maskCitingPaper: true,
    })))
    expect(await screen.findByText(/Last sheet: 4 flagged \+ 2 metadata discrepancy/)).toBeInTheDocument()
  })

  it('makes a validation sheet and scores rater sheets with Wilson CIs and kappa', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: completedRun })
    mocks.makeValidationSample.mockResolvedValue({
      data: {
        ...completedRun,
        files: [...completedRun.files, { name: 'validation_sheet.csv', size: 100 }, { name: 'validation_key.json', size: 100 }],
        validation: { frame: { sampled: { flagged: 3, unflagged_verified: 3 } } },
      },
    })
    const result = {
      flag_precision: { numerator: 2, denominator: 3, estimate: 0.666667, wilson_95_low: 0.2077, wilson_95_high: 0.9389 },
      false_omission_rate_unflagged: { numerator: 0, denominator: 3, estimate: 0, wilson_95_low: 0, wilson_95_high: 0.5615 },
      flag_precision_by_basis: { not_found: { numerator: 2, denominator: 3, estimate: 0.666667, wilson_95_low: 0.2077, wilson_95_high: 0.9389 } },
      agreement: { raters: 2, items_rated_by_all: 6, percent_agreement: 0.833333, fleiss_kappa: 0.657, cohen_kappa: 0.667 },
      rated: { flagged: 3, unflagged_verified: 3 },
      unsure: { flagged: 0, unflagged_verified: 0 },
      population_estimate: null,
      consensus_rule: 'majority label per item',
    }
    mocks.scoreRunValidation.mockResolvedValue({ data: { result, note: NOTE } })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')

    fireEvent.change(screen.getByLabelText('N references'), { target: { value: '6' } })
    fireEvent.click(screen.getByRole('button', { name: 'Make validation sheet' }))
    await waitFor(() => expect(mocks.makeValidationSample).toHaveBeenCalledWith(RUN_ID, {
      n: 6, flaggedFraction: 0.5, seed: 5, strata: null, by: null, maskCitingPaper: false,
    }))
    expect(await screen.findByText(/Last sheet: 3 flagged \+ 3 unflagged/)).toBeInTheDocument()

    fireEvent.change(screen.getByTestId('validation-sheets-input'), {
      target: { files: [new File(['a'], 'alice.csv'), new File(['b'], 'bob.csv')] },
    })
    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, validation_result: result } })
    fireEvent.click(screen.getByRole('button', { name: 'Score sheets' }))
    await waitFor(() => expect(mocks.scoreRunValidation).toHaveBeenCalled())
    const body = mocks.scoreRunValidation.mock.calls[0][1]
    expect(body.getAll('sheets')).toHaveLength(2)
    expect(body.has('key')).toBe(false)

    const score = await screen.findByTestId('validation-score')
    expect(score).toHaveTextContent('66.7%')
    expect(score).toHaveTextContent('Wilson 95% 20.8–93.9%')
    expect(score).toHaveTextContent('0.667')
    expect(score).toHaveTextContent('0.657')
  })

  it('resumes with --retry-indeterminate', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'completed' } })
    mocks.resumeResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'queued' } })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    fireEvent.click(screen.getByLabelText(/Retry indeterminate references/))
    fireEvent.click(screen.getByRole('button', { name: 'Resume run' }))
    await waitFor(() => expect(mocks.resumeResearchRun).toHaveBeenCalled())
    const body = mocks.resumeResearchRun.mock.calls[0][1]
    expect(body.get('retry_indeterminate')).toBe('true')
    expect(body.get('retry_failed')).toBe('false')
    expect(body.has('retry_sources')).toBe(false)
  })

  it('resumes with --retry-sources', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'completed' } })
    mocks.resumeResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'queued' } })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    const sources = screen.getByLabelText('Only where these sources failed')
    expect(sources).toBeDisabled()
    fireEvent.click(screen.getByLabelText(/Retry indeterminate references/))
    fireEvent.change(sources, { target: { value: ' semantic_scholar ' } })
    fireEvent.click(screen.getByRole('button', { name: 'Resume run' }))
    await waitFor(() => expect(mocks.resumeResearchRun).toHaveBeenCalled())
    const body = mocks.resumeResearchRun.mock.calls[0][1]
    expect(body.get('retry_indeterminate')).toBe('true')
    expect(body.get('retry_sources')).toBe('semantic_scholar')
  })

  it('offers resume for a stopped run without resending stored credentials', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'cancelled' } })
    mocks.resumeResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'queued' } })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    fireEvent.click(screen.getByLabelText('Retry failed papers'))
    fireEvent.click(screen.getByRole('button', { name: 'Resume run' }))
    await waitFor(() => expect(mocks.resumeResearchRun).toHaveBeenCalled())
    const body = mocks.resumeResearchRun.mock.calls[0][1]
    expect(body.get('retry_failed')).toBe('true')
    expect(body.get('retry_indeterminate')).toBe('false')
    // A deterministic run sends no LLM key on resume either.
    expect(body.has('api_key')).toBe(false)
    expect(body.has('contact_email')).toBe(false)
  })

  it('shows the --retry-indeterminate pass while it runs', async () => {
    mocks.getResearchRun.mockResolvedValue({
      data: { ...completedRun, status: 'running', summary: null, files: [], progress: { completed: 3, total: 3 } },
    })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    await waitFor(() => expect(mocks.ws.connect).toHaveBeenCalled())
    act(() => {
      mocks.ws.handlers.onMessage({
        type: 'run_progress', run_id: RUN_ID,
        progress: {
          completed: 3, total: 3, phase: 'retry_indeterminate', retry_done: 40, retry_total: 160,
          retry_recovered: 31, retry_papers_done: 12, retry_papers_total: 50, eta_seconds: 90,
        },
      })
    })
    expect(screen.getByText('Re-checking references a source could not answer for')).toBeInTheDocument()
    expect(screen.getByText('40 / 160 (25%)')).toBeInTheDocument()
    expect(screen.getByText(/31 now answered · paper 12 of 50/)).toBeInTheDocument()
  })

  it('resumes with --retry-failed transient', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'completed' } })
    mocks.resumeResearchRun.mockResolvedValue({ data: { ...completedRun, status: 'queued' } })
    render(<ResearchRunView runId={RUN_ID} />)
    await screen.findByText('Pilot')
    const transient = screen.getByLabelText(/Only rate-limited or unreachable sources/)
    expect(transient).toBeDisabled()
    fireEvent.click(screen.getByLabelText('Retry failed papers'))
    expect(transient).not.toBeDisabled()
    fireEvent.click(transient)
    fireEvent.click(screen.getByRole('button', { name: 'Resume run' }))
    await waitFor(() => expect(mocks.resumeResearchRun).toHaveBeenCalled())
    expect(mocks.resumeResearchRun.mock.calls[0][1].get('retry_failed')).toBe('transient')
  })
})
