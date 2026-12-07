import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import BenchmarkView, { BenchmarkUpload } from './BenchmarkView'

const RUN_ID = 'c'.repeat(32)

const mocks = vi.hoisted(() => ({
  getResearchRun: vi.fn(),
  cancelResearchRun: vi.fn(),
  deleteResearchRun: vi.fn(),
  startBenchmark: vi.fn(),
  uploadBenchmark: vi.fn(),
  downloadResearchFile: vi.fn(),
  ws: { handlers: null, connect: vi.fn(), disconnect: vi.fn() },
}))

vi.mock('../../utils/api', () => ({
  getResearchRun: mocks.getResearchRun,
  cancelResearchRun: mocks.cancelResearchRun,
  deleteResearchRun: mocks.deleteResearchRun,
  startBenchmark: mocks.startBenchmark,
  uploadBenchmark: mocks.uploadBenchmark,
  downloadResearchFile: mocks.downloadResearchFile,
}))
vi.mock('../../hooks/useWebSocket', () => ({
  useWebSocket: (_sessionId, handlers) => {
    mocks.ws.handlers = handlers
    return { connect: mocks.ws.connect, disconnect: mocks.ws.disconnect, send: vi.fn() }
  },
}))
vi.mock('../../utils/llmRequestFields', async (importOriginal) => ({
  ...(await importOriginal()),
  collectLlmRequestFields: () => ({
    fields: { use_llm: true, llm_provider: 'openai', api_key: 'mine', semantic_scholar_api_key: 's2' },
  }),
}))

const inspection = {
  columns: ['citation', 'label', 'hallucination_type', 'title'],
  rows: 6,
  label_column: 'label',
  text_column: 'citation',
  has_structured_title: true,
  label_values: [{ value: 'VALID', count: 3 }, { value: 'HALLUCINATED', count: 3 }],
  default_fabricated_values: ['fabricated', 'hallucinated'],
  default_valid_values: ['valid'],
  detected_fabricated_values: ['HALLUCINATED'],
}

const draft = {
  run_id: RUN_ID, kind: 'benchmark', label: 'bench.csv', status: 'draft', created_at: 1765000000,
  options: { input_name: 'benchmark.csv' }, inspection, files: [], summary: null,
}

const rule = (tp, fp, fn, tn) => ({
  description: 'Flag anything the checker could not verify.',
  tp, fp, fn, tn,
  precision: { value: tp / (tp + fp), n: tp + fp, ci95: [0.2, 0.9] },
  recall: { value: tp / (tp + fn), n: tp + fn, ci95: [0.3, 0.95] },
  false_positive_rate: { value: fp / (fp + tn), n: fp + tn, ci95: [0, 0.5] },
  flagged_by_group: { fabricated_title: { flagged: 2, n: 2 }, none: { flagged: 1, n: 3 } },
})

const summary = {
  total: 6, scored: 5, max_failed_sources: 0, indeterminate: 1, extraction_failed: 0,
  labels: { fabricated: 3, valid: 3 },
  excluded_by_label: { indeterminate: { fabricated: 1, valid: 0 }, extraction_failed: { fabricated: 0, valid: 0 } },
  source_failures: { crossref: 1 },
  rules: { strict: rule(2, 1, 0, 2), identity: rule(2, 0, 0, 3), hallucination: rule(1, 0, 1, 3) },
}

describe('BenchmarkUpload', () => {
  beforeEach(() => vi.clearAllMocks())

  it('uploads a labelled file and rejects other types', async () => {
    const onCreated = vi.fn()
    mocks.uploadBenchmark.mockResolvedValue({ data: draft })
    render(<BenchmarkUpload onCreated={onCreated} />)
    const input = screen.getByTestId('benchmark-file-input')
    fireEvent.change(input, { target: { files: [new File(['x'], 'bench.xlsx')] } })
    expect(screen.getByRole('alert')).toHaveTextContent('.csv, .jsonl or .json')

    fireEvent.change(input, { target: { files: [new File(['label\n'], 'bench.csv')] } })
    fireEvent.click(screen.getByRole('button', { name: 'Upload and detect columns' }))
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(draft))
    expect(mocks.uploadBenchmark.mock.calls[0][0].get('file').name).toBe('bench.csv')
  })
})

describe('BenchmarkView', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.ws.handlers = null
  })

  it('shows detected columns with overrides and starts with the chosen settings', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: draft })
    mocks.startBenchmark.mockResolvedValue({ data: { ...draft, status: 'queued' } })
    render(<BenchmarkView runId={RUN_ID} />)

    const labelSelect = await screen.findByLabelText('Label column')
    expect(labelSelect).toHaveValue('label')
    expect(screen.getByLabelText('Citation text column')).toHaveValue('citation')
    expect(screen.getByText(/6 rows · 4 columns detected/)).toBeInTheDocument()
    const values = screen.getByTestId('benchmark-label-values')
    expect(within(values).getByLabelText('HALLUCINATED (3)')).toBeChecked()
    expect(within(values).getByLabelText('VALID (3)')).not.toBeChecked()

    fireEvent.change(screen.getByLabelText('Group column (optional)'), { target: { value: 'hallucination_type' } })
    fireEvent.change(screen.getByLabelText('Sample size'), { target: { value: '4' } })
    fireEvent.change(screen.getByLabelText('Seed'), { target: { value: '9' } })
    fireEvent.change(screen.getByLabelText('Max failed sources'), { target: { value: '1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Run benchmark' }))

    await waitFor(() => expect(mocks.startBenchmark).toHaveBeenCalled())
    const [runId, payload] = mocks.startBenchmark.mock.calls[0]
    expect(runId).toBe(RUN_ID)
    expect(payload).toMatchObject({
      label_column: 'label', text_column: 'citation', group_column: 'hallucination_type',
      fabricated_values: ['HALLUCINATED'], sample: 4, seed: 9, max_failed_sources: 1,
      no_llm: false, llm_provider: 'openai', api_key: 'mine',
    })
  })

  it('asks for typed values when another label column is chosen', async () => {
    mocks.getResearchRun.mockResolvedValue({ data: draft })
    render(<BenchmarkView runId={RUN_ID} />)
    fireEvent.change(await screen.findByLabelText('Label column'), { target: { value: 'hallucination_type' } })
    expect(screen.queryByTestId('benchmark-label-values')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Fabricated values')).toBeInTheDocument()
  })

  it('shows live progress with Stop, then the metrics and downloads', async () => {
    mocks.getResearchRun.mockResolvedValue({
      data: { ...draft, status: 'running', progress: { completed: 1, total: 6 } },
    })
    mocks.cancelResearchRun.mockResolvedValue({ data: {} })
    render(<BenchmarkView runId={RUN_ID} />)
    expect(await screen.findByText('1 / 6 (17%)')).toBeInTheDocument()
    expect(screen.queryByText('Run benchmark')).not.toBeInTheDocument()

    act(() => {
      mocks.ws.handlers.onMessage({ type: 'run_progress', run_id: RUN_ID, progress: { completed: 3, total: 6 } })
    })
    expect(screen.getByText('3 / 6 (50%)')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Stop' }))
    await waitFor(() => expect(mocks.cancelResearchRun).toHaveBeenCalledWith(RUN_ID))

    mocks.getResearchRun.mockResolvedValue({
      data: {
        ...draft, status: 'completed', summary,
        options: { ...draft.options, label_column: 'label', fabricated_values: ['HALLUCINATED'] },
        files: [{ name: 'results.jsonl', size: 900 }, { name: 'summary.json', size: 300 }],
      },
    })
    act(() => {
      mocks.ws.handlers.onMessage({ type: 'run_finished', run_id: RUN_ID, status: 'completed' })
    })
    const results = await screen.findByTestId('benchmark-results')
    expect(within(results).getByText('Rule: strict')).toBeInTheDocument()
    expect(within(results).getByText('Rule: identity')).toBeInTheDocument()
    expect(within(results).getByText('Rule: hallucination')).toBeInTheDocument()
    expect(within(results).getAllByLabelText('Confusion matrix')).toHaveLength(3)
    expect(within(results).getByText('fabricated_title')).toBeInTheDocument()
    expect(results).toHaveTextContent('Indeterminate1')
    expect(results).toHaveTextContent('Extraction failed0')
    expect(results).toHaveTextContent('crossref (1)')
    expect(screen.getByTitle('Download results.jsonl')).toBeInTheDocument()
    expect(screen.getByTitle('Download summary.json')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Run again/ })).toBeInTheDocument()
  })
})
