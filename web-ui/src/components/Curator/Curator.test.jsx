import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import CuratorWorkspace from './CuratorWorkspace'
import { useCuratorStore } from '../../stores/useCuratorStore'
import { buildSchema, columnName, countCells, licenceName, newField, parseAllowed, parseIdentifiers, sortFiles, tableLines, usageText } from './model'
import { buildPaperList } from './PaperPicker'
import { computeHighlights } from '../MainPanel/NativePdfViewer'

const mocks = vi.hoisted(() => Object.fromEntries([
  'listCurationRuns', 'cancelCurationRun', 'deleteCurationRun', 'startFullText', 'searchFullTextAgain', 'getFullText', 'downloadFullText',
  'downloadFullTextFile', 'validateSchema', 'proposeSchema', 'startDataset', 'resumeDataset', 'getDataset', 'getDatasetRows',
  'getCellEvidence', 'getDatasetSource', 'exportDataset', 'getPaperPdf',
].map((name) => [name, vi.fn()])))
vi.mock('pdfjs-dist', () => ({ GlobalWorkerOptions: {}, getDocument: vi.fn(), Util: {} }))
vi.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({ default: '' }))
vi.mock('../../utils/api', () => mocks)
vi.mock('../../hooks/useWebSocket', () => ({ useWebSocket: () => ({ connect: vi.fn(), disconnect: vi.fn(), send: vi.fn() }) }))
vi.mock('../../utils/llmRequestFields', async (original) => ({
  ...(await original()),
  collectLlmRequestFields: () => ({ fields: { llm_config_id: 1, llm_provider: 'openai' }, config: { provider: 'openai', model: 'm1' } }),
}))
vi.mock('../../utils/download', () => ({ downloadBlob: vi.fn(), filenameFromDisposition: (_header, name) => name }))

const cell = (status, display, extra = {}) => ({
  status, display, printed: display, unit: '', reason: '', reason_text: '', status_label: { verified: 'Found in source', unverified: 'Not verified', not_found: 'Not reported by the model' }[status], ...extra,
})
const ROWS = [
  { row_id: 'p0001-r0001', held: false, warnings: [], cells: { arm: cell('verified', 'A'), dose: cell('verified', '<1.5', { unit: 'mg' }) } },
  { row_id: 'p0001-r0002', held: false, warnings: [], cells: { arm: cell('verified', 'B'), dose: cell('unverified', '', { printed: '62', reason_text: 'The quoted text is not in the source.' }) } },
]
const paper = (id, status, extra = {}) => ({ paper_id: id, spec: `10.5555/${id}`, label: `10.5555/${id}`, title: `Paper ${id}`, status, reason: '', trace: [], supplements: [], warnings: [], candidates: [], rows: 0, ...extra })
const RUN = {
  run_id: 'a'.repeat(32), kind: 'dataset', label: 'Doses', status: 'completed', progress: {}, meaning: 'Found in source means the quoted text is in the file.',
  schema: { title: 'Doses', row_definition: 'arm', fields: [{ name: 'arm', type: 'text', unit: '' }, { name: 'dose', type: 'number', unit: 'mg' }] },
  papers: [paper('p0001', 'done', { rows: 2 }), paper('p0002', 'no_text', { reason: 'No open copy found by the sources tried (7).', trace: [{ step: 'openalex', source: 'OpenAlex', message: 'Listed, but not open access' }] })],
  options: { max_tokens_per_run: null, max_usd_per_run: null },
  summary: { status: 'completed', outcome: 'finished_with_gaps', retryable: 1, papers_with_rows: 1, reason: '', papers: 2, rows: 2, paper_states: { done: 1, partly_read: 0, failed: 0, no_text: 1, cancelled: 0, queued: 0 },
    cells: { verified: 3, unverified: 1, conflict: 0, not_found: 0, not_processed: 0 }, usage: { calls: 1, input_tokens: 100, output_tokens: 20, cost_usd: null, calls_without_tokens: 0 } },
}
const evidence = (overrides = {}) => ({ data: {
  cell: { ...ROWS[0].cells.dose, field: 'dose', source_string: '<1.5', context: 'row: A; column: Dose (mg)', notes: [], conversion: {}, block_id: 'T1', part: 'cell', page: null, sheet: 'S', address: 'B2' },
  file: { file_id: 'f', name: 'doses.xlsx', source: 'Supplied by the user', license: '', url: '' }, page: null, rects: [], value_rects: [], note: '', can_show_pdf: false,
  excerpt: { kind: 'table', sheet: 'S', columns: ['A', 'B'], rows_total: 2, rows: [{ label: '2', cells: [{ text: 'A' }, { text: '<1.5', target: true }] }] }, ...overrides,
} })

const open = async ({ draft, ...state }) => {
  render(<><button id="curator-open">entry</button><CuratorWorkspace /></>)
  act(() => useCuratorStore.setState({ isOpen: true, draft: null, draftOpen: false, moveFocus: false, datasetRunId: null, fullTextRunId: null, tab: 'datasets', ...state }))
  if (draft) act(() => useCuratorStore.getState().startDraft(draft))
}

beforeEach(() => {
  vi.clearAllMocks()
  act(() => useCuratorStore.setState({ isOpen: false, tab: 'fulltext', draft: null, datasetRunId: null, fullTextRunId: null, draftOpen: false }))
  mocks.listCurationRuns.mockResolvedValue({ data: { runs: [] } })
  mocks.getDataset.mockResolvedValue({ data: RUN })
  mocks.getDatasetRows.mockResolvedValue({ data: { papers: [{ paper_id: 'p0001', rows: ROWS }, { paper_id: 'p0002', rows: [] }] } })
  mocks.getCellEvidence.mockResolvedValue(evidence())
})

describe('helpers', () => {
  it('builds the schema file the command line reads', () => {
    expect(columnName('Dose (mg)')).toBe('dose_mg')
    expect(columnName('5 day')).toBe('f_5_day')
    expect(parseAllowed('randomised = randomized, RCT; observational')).toEqual([
      { value: 'randomised', synonyms: ['randomized', 'RCT'] }, { value: 'observational', synonyms: [] }])
    const schema = buildSchema({ title: 'T', rowDefinition: 'arm', fields: [newField({ name: 'a', type: 'text', unit: 'mg', allowedText: 'x;y' })] }, true)
    expect(schema.confirmed).toBe(true)
    expect(schema.fields[0]).toMatchObject({ unit: '', allowed_values: [], origin: 'user' })
  })

  it('reports duplicate identifiers and unsupported files', () => {
    expect(parseIdentifiers('10.5555/a\n# note\n10.5555/A\nPMC1')).toEqual({ unique: ['10.5555/a', 'PMC1'], duplicates: 1 })
    const { accepted, rejected } = sortFiles([new File(['x'], 'a.pdf'), new File(['x'], 'a.pdf'), new File(['x'], 'b.docx')])
    expect(accepted).toHaveLength(1)
    expect(rejected).toEqual(['b.docx: .docx is not supported.'])
  })

  it('attaches a supplement to its paper', () => {
    const uploads = [{ file: { name: 'a.pdf' }, belongsTo: '' }, { file: { name: 's.xlsx' }, belongsTo: 'a.pdf' }, { file: { name: 't.csv' }, belongsTo: '10.5555/x' }]
    expect(buildPaperList([{ spec: '10.5555/x' }], uploads).list).toEqual([{ spec: '10.5555/x', files: [2] }, { spec: '', files: [0, 1] }])
  })

  it('keeps papers without rows visible and never shows an unknown cost as a number', () => {
    const lines = tableLines(RUN.papers, { p0001: ROWS })
    expect(lines.map((line) => line.kind)).toEqual(['row', 'row', 'message'])
    expect(tableLines(RUN.papers, { p0001: ROWS }, { filter: 'unverified' }).map((line) => line.key)).toEqual(['p0001-r0002'])
    expect(countCells({ p0001: ROWS })).toEqual({ all: 4, verified: 3, unverified: 1, not_found: 0 })
    expect(usageText(RUN.summary.usage)).toContain('Cost not known for this model.')
    expect(usageText(RUN.summary.usage)).not.toContain('$')
  })

  it('draws given rectangles on their page only and never searches for them', () => {
    const raw = { pageNumber: 2, width: 200, height: 100, pageText: 'exactly this text', items: [{ start: 0, end: 17, x: 0, y: 0, w: 50, h: 10 }] }
    const span = { kind: 'value', page: 2, rects: [{ x: 0.5, y: 0.5, w: 0.1, h: 0.1 }], quote: 'exactly this text' }
    expect(computeHighlights(raw, [span]).highlights).toMatchObject([{ x: 100, y: 50, w: 20, h: 10 }])
    expect(computeHighlights({ ...raw, pageNumber: 1 }, [span]).highlights).toEqual([])
    expect(computeHighlights(raw, [{ ...span, rects: [] }]).highlights).toEqual([])
  })
})

describe('CuratorWorkspace', () => {
  it('takes focus, makes the app behind it inert and gives focus back', async () => {
    await open({ tab: 'fulltext' })
    const dialog = screen.getByRole('dialog', { name: 'Full text and datasets' })
    expect(dialog).toHaveFocus()
    expect(screen.getByText('entry').inert).toBe(true)
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(dialog).toBeInTheDocument()
    fireEvent.click(screen.getByText('Back to checks'))
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByText('entry')).toHaveFocus()
  })

  it('does not let a file drop reach the reference checker', async () => {
    await open({ tab: 'fulltext' })
    const reached = vi.fn()
    document.addEventListener('drop', reached)
    fireEvent.drop(screen.getByText('Or drop PDF, XML, XLSX or CSV files here.'), { dataTransfer: { files: [new File(['x'], 'mine.pdf')] } })
    document.removeEventListener('drop', reached)
    expect(reached).not.toHaveBeenCalled()
    expect(await screen.findByText('mine.pdf')).toBeInTheDocument()
  })

  it('searches, shows the steps and separates a miss from no answer', async () => {
    const result = (index, status, message, extra = {}) => ({ index, requested: `10.5555/${index}`, status, message, files: [], supplements: [], warnings: [], candidates: [], notice: '', trace: [{ step: 'arxiv', source: 'arXiv', message: 'Skipped: no arXiv ID for this paper' }], ids: { title: '' }, ...extra })
    mocks.startFullText.mockResolvedValue({ data: { run_id: 'b'.repeat(32) } })
    mocks.getFullText.mockResolvedValue({ data: { run_id: 'b'.repeat(32), status: 'completed', progress: {}, manifest: { papers: [
      result(1, 'not_found', 'No open copy found by the sources tried (3).'), result(2, 'could_not_check', 'Could not check: 1 source did not give an answer (OpenAlex). An open copy may exist.'),
      result(3, 'needs_confirmation', 'Candidates found, not confirmed.', { candidates: [{ title: 'A title', authors: ['Roe J'], year: 2021, spec: 'doi:10.5555/c' }] }),
      result(4, 'not_found', 'No open copy found by the sources tried (4).', { searched_as: 'doi:10.5555/d', requested: 'Typed title',
        choices: [{ title: 'D title', authors: ['Roe J'], year: 2021, spec: 'doi:10.5555/d' }, { title: 'E title', authors: ['Doe J'], year: 2020, spec: 'doi:10.5555/e' }] })] } } })
    await open({ tab: 'fulltext' })
    fireEvent.change(screen.getByLabelText('Papers'), { target: { value: '10.5555/1\n10.5555/1' } })
    expect(screen.getByText(/1 duplicate will be left out/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Find full text' }))
    expect(await screen.findAllByText('No open copy found')).toHaveLength(2)
    expect(mocks.startFullText.mock.calls[0][0].get('identifiers')).toBe('10.5555/1')
    expect(screen.getByText('Could not check')).toBeInTheDocument()
    fireEvent.click(screen.getAllByRole('button', { name: 'Show steps' })[0])
    expect(screen.getByText(/no arXiv ID for this paper/)).toBeInTheDocument()
    // The list stays: only this paper is searched again.
    fireEvent.click(screen.getByRole('button', { name: 'Use this paper: A title, doi:10.5555/c' }))
    expect(screen.getByText(/of 4 papers found/).closest('[tabindex="-1"]')).toHaveFocus()
    await waitFor(() => expect(mocks.searchFullTextAgain).toHaveBeenCalledWith('b'.repeat(32), 3, expect.objectContaining({ spec: 'doi:10.5555/c' })))
    expect(mocks.startFullText).toHaveBeenCalledTimes(1)
    expect(screen.getAllByText('No open copy found')).toHaveLength(2)
    expect(screen.getByText(/You entered: 10.5555\/1/)).toBeInTheDocument()
    // A wrong choice can be replaced by another candidate.
    await waitFor(() => expect(screen.getByRole('button', { name: 'Choose another paper' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: 'Choose another paper' }))
    expect(screen.queryByRole('button', { name: /D title/ })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Use this paper: E title, doi:10.5555/e' }))
    await waitFor(() => expect(mocks.searchFullTextAgain).toHaveBeenLastCalledWith('b'.repeat(32), 4, expect.objectContaining({ spec: 'doi:10.5555/e' })))
    expect(screen.queryByLabelText('Papers')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'New search' }))
    expect(screen.getByLabelText('Papers')).toHaveValue('10.5555/1\n10.5555/1')
  })

  it('marks proposed fields, shows field errors and starts with a confirmed table', async () => {
    mocks.proposeSchema.mockResolvedValue({ data: { schema: { title: 'Doses', row_definition: 'arm', fields: [{ name: 'dose', type: 'number', unit: 'mg', is_key: true, allowed_values: [] }] } } })
    mocks.validateSchema.mockResolvedValueOnce({ data: { valid: false, unknown_units: [], errors: [{ field: 0, input: 'name', message: 'Give this field a name.' }] } })
    mocks.validateSchema.mockResolvedValue({ data: { valid: true, unknown_units: [], errors: [] } })
    mocks.startDataset.mockResolvedValue({ data: { run_id: RUN.run_id } })
    await open({ draft: { papers: [{ spec: '10.5555/x' }] } })
    fireEvent.change(screen.getByLabelText('Describe the table (optional)'), { target: { value: 'doses per arm' } })
    fireEvent.click(screen.getByRole('button', { name: 'Propose fields' }))
    expect(await screen.findByText('Proposed')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Keep proposed fields and continue' }))
    expect(await screen.findByText('Give this field a name.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Keep proposed fields and continue' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Next' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Extract from 1 paper' }))
    await waitFor(() => expect(mocks.startDataset).toHaveBeenCalled())
    const form = mocks.startDataset.mock.calls[0][0]
    expect(JSON.parse(form.get('table'))).toMatchObject({ confirmed: true, fields: [{ name: 'dose', unit: 'mg' }] })
    expect(JSON.parse(form.get('papers'))).toEqual([{ spec: '10.5555/x', files: [] }])
  })

  it('keeps focus on a moved field and slides it only when motion is allowed', async () => {
    const animate = vi.fn()
    const original = Element.prototype.animate
    const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function top() {
      return { top: this.dataset.moveId ? Array.from(this.parentElement.children).indexOf(this) * 100 : 0 }
    })
    Element.prototype.animate = animate
    const reduce = vi.spyOn(window, 'matchMedia').mockReturnValue({ matches: false })
    try {
      await open({ draft: { schema: RUN.schema } })
      const down = screen.getByLabelText('Move field 1 down')
      down.focus()
      fireEvent.click(down)
      expect(animate).toHaveBeenCalledTimes(2)
      expect(document.activeElement.closest('[data-move-id]').querySelector('input').value).toBe('arm')
      reduce.mockReturnValue({ matches: true })
      fireEvent.click(screen.getByLabelText('Move field 1 down'))
      expect(animate).toHaveBeenCalledTimes(2)
    } finally {
      rect.mockRestore()
      reduce.mockRestore()
      Element.prototype.animate = original
    }
  })

  it('moves through the table by keyboard and opens the source of a cell', async () => {
    await open({ datasetRunId: RUN.run_id })
    const first = await screen.findByRole('gridcell', { name: 'arm, A, Found in source' })
    expect(first).toHaveAttribute('tabindex', '0')
    expect(screen.getByText(/No open copy found by the sources tried/)).toBeInTheDocument()
    first.focus()
    fireEvent.keyDown(first, { key: 'ArrowRight' })
    const dose = screen.getByRole('gridcell', { name: 'dose, <1.5 mg, Found in source' })
    await waitFor(() => expect(dose).toHaveFocus())
    fireEvent.keyDown(dose, { key: 'Enter' })
    const pane = await screen.findByRole('region', { name: 'Source' })
    expect(await within(pane).findByText('Context: row: A; column: Dose (mg)')).toBeInTheDocument()
    expect(mocks.getCellEvidence).toHaveBeenCalledWith(RUN.run_id, 'p0001', 'p0001-r0001', 'dose')
    expect(within(pane).getByRole('cell', { current: true })).toHaveTextContent('<1.5')
    fireEvent.keyDown(pane, { key: 'Escape' })
    expect(screen.queryByRole('region', { name: 'Source' })).toBeNull()
    expect(screen.getByRole('dialog', { name: 'Full text and datasets' })).toBeInTheDocument()
  })

  it('keeps the setup while the user looks elsewhere and asks before discarding it', async () => {
    await open({ draft: {} })
    expect(screen.getByRole('heading', { name: 'Step 1: Fields' })).toHaveFocus()
    fireEvent.change(screen.getByLabelText('Name of the dataset'), { target: { value: 'My doses' } })
    fireEvent.click(screen.getByRole('tab', { name: 'Full text' }))
    fireEvent.click(screen.getByRole('tab', { name: 'Datasets' }))
    expect(screen.getByLabelText('Name of the dataset')).toHaveValue('My doses')
    act(() => useCuratorStore.getState().openDataset(RUN.run_id))
    await screen.findByRole('grid')
    fireEvent.click(screen.getByRole('button', { name: 'Runs' }))
    fireEvent.click(screen.getByRole('button', { name: 'Continue setup' }))
    expect(screen.getByLabelText('Name of the dataset')).toHaveValue('My doses')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }))
    expect(screen.getByLabelText('Name of the dataset')).toHaveValue('My doses')
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(screen.queryByLabelText('Name of the dataset')).toBeNull()
  })

  it('shows and focuses the message when no field identifies the row, and clears messages as they are dealt with', async () => {
    const message = 'Mark at least one field as identifying the row, or use one row per paper.'
    mocks.validateSchema.mockResolvedValueOnce({ data: { valid: false, unknown_units: [], errors: [{ field: null, input: 'is_key', message }] } })
    await open({ draft: { schema: RUN.schema } })
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText(message)).toBeInTheDocument()
    await waitFor(() => expect(document.activeElement).toHaveTextContent(message))
    const box = screen.getAllByRole('checkbox', { name: 'Identifies the row' })[0]
    expect(box).toHaveAccessibleDescription(message)
    fireEvent.click(box)
    expect(screen.queryByText(message)).toBeNull()

    mocks.validateSchema.mockResolvedValueOnce({ data: { valid: false, unknown_units: [], errors: [{ field: 0, input: 'name', message: 'Bad name.' }] } })
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('Bad name.')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Move field 1 down'))
    expect(screen.getByLabelText('Field 2: name')).toHaveAttribute('aria-invalid', 'true')
    fireEvent.change(screen.getByLabelText('Field 2: name'), { target: { value: 'group' } })
    expect(screen.queryByText('Bad name.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Add field' }))
    await waitFor(() => expect(screen.getByLabelText('Field 3: name')).toHaveFocus())
  })

  it('names the files a copy leaves out', async () => {
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, papers: [{ ...RUN.papers[0], spec: '', upload_names: ['mine.pdf'] }, RUN.papers[1]] } })
    mocks.validateSchema.mockResolvedValue({ data: { valid: true, unknown_units: [], errors: [] } })
    await open({ datasetRunId: RUN.run_id })
    fireEvent.click(await screen.findByRole('button', { name: 'Duplicate and edit' }))
    fireEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText(/This file was not copied. Add it again: mine.pdf/)).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Step 2: Papers' })).toHaveFocus()
  })

  it('asks for new limits before a run at its limit goes on', async () => {
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, status: 'failed', options: { max_tokens_per_run: 100, max_usd_per_run: null },
      summary: { ...RUN.summary, status: 'budget_reached', outcome: 'budget_reached', reason: 'This run has used 120 tokens and its limit is 100 tokens.',
        paper_states: { ...RUN.summary.paper_states, no_text: 0, cancelled: 1 } } } })
    mocks.resumeDataset.mockResolvedValue({ data: {} })
    await open({ datasetRunId: RUN.run_id })
    expect(await screen.findByText('Limit reached')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Resume' }))
    expect(mocks.resumeDataset).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('Stop after this many tokens'), { target: { value: '5000' } })
    fireEvent.click(within(screen.getByRole('dialog', { name: 'Resume with new limits' })).getByRole('button', { name: 'Resume' }))
    await waitFor(() => expect(mocks.resumeDataset).toHaveBeenCalledWith(RUN.run_id, expect.objectContaining({ max_tokens_per_run: 5000, max_usd_per_run: 0 })))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Doses' })).toHaveFocus())
  })

  it('lets the user choose between the candidates of a title', async () => {
    const unsure = paper('p0002', 'no_text', { candidates: [{ spec: 'doi:10.5555/c', title: 'A title', authors: ['Roe J'], year: 2021 }], reason: 'Candidates found, not confirmed.' })
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, papers: [RUN.papers[0], unsure] } })
    mocks.resumeDataset.mockResolvedValue({ data: {} })
    await open({ datasetRunId: RUN.run_id })
    fireEvent.click(await screen.findByRole('button', { name: 'Choose the paper' }))
    fireEvent.click(screen.getByRole('button', { name: 'Use this paper: A title' }))
    await waitFor(() => expect(mocks.resumeDataset).toHaveBeenCalledWith(RUN.run_id, expect.objectContaining({ choose: { paper_id: 'p0002', spec: 'doi:10.5555/c' } })))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Doses' })).toHaveFocus())
  })

  it('keeps the entered title and the other candidates after a choice', async () => {
    const choices = [{ spec: 'doi:10.5555/c', title: 'C title', authors: [], year: 2021 }, { spec: 'doi:10.5555/d', title: 'D title', authors: [], year: 2020 }]
    const missed = paper('p0002', 'no_text', { spec: 'doi:10.5555/c', entered: 'typed words', choices, reason: 'No open copy found.' })
    const read = paper('p0001', 'done', { spec: 'doi:10.5555/d', entered: 'other words', choices, rows: 2 })
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, papers: [read, missed] } })
    mocks.resumeDataset.mockResolvedValue({ data: {} })
    await open({ datasetRunId: RUN.run_id })
    expect(await screen.findByText(/You entered "typed words"/)).toBeInTheDocument()
    // A paper that gave rows can be replaced too, and the dialog says that its rows go.
    fireEvent.click(screen.getByRole('button', { name: 'Choose another paper for other words' }))
    expect(screen.getByText(/The 2 rows from doi:10.5555\/d will be removed/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Use this paper: C title' }))
    await waitFor(() => expect(mocks.resumeDataset).toHaveBeenCalledWith(RUN.run_id, expect.objectContaining({ choose: { paper_id: 'p0001', spec: 'doi:10.5555/c' } })))
  })

  it('says how to replace a file that cannot be read', async () => {
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, papers: [RUN.papers[0], paper('p0002', 'no_text', { spec: '', label: 'scan.pdf', upload_names: ['scan.pdf'], reason: 'The file has no text layer.' })] } })
    await open({ datasetRunId: RUN.run_id })
    expect(await screen.findByText(/To use another file, choose Duplicate and edit; the copy reads all papers again/)).toBeInTheDocument()
  })

  it('shows papers of a resumed run as waiting or working, never as stopped', async () => {
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, status: 'running', progress: { completed: 0, total: 2, working: [{ paper_id: 'p0002', step: 'extracting' }] },
      papers: [paper('p0002', 'cancelled', { reason: 'Stopped before this paper was finished.' }), paper('p0003', 'cancelled', { reason: 'Stopped before this paper was finished.' })] } })
    mocks.getDatasetRows.mockResolvedValue({ data: { papers: [] } })
    await open({ datasetRunId: RUN.run_id })
    expect(await screen.findByText('Working: extracting')).toBeInTheDocument()
    expect(screen.getByText('Waiting')).toBeInTheDocument()
    expect(document.body.textContent).not.toMatch(/Stopped/)
  })

  it('loads the PDF of the paper the evidence belongs to', async () => {
    const other = { ...ROWS[0], row_id: 'p0002-r0001' }
    mocks.getDataset.mockResolvedValue({ data: { ...RUN, papers: [paper('p0001', 'done', { rows: 2 }), paper('p0002', 'done', { rows: 1 })] } })
    mocks.getDatasetRows.mockResolvedValue({ data: { papers: [{ paper_id: 'p0001', rows: ROWS }, { paper_id: 'p0002', rows: [other] }] } })
    mocks.getCellEvidence.mockImplementation(async (_run, id) => evidence({ can_show_pdf: true, excerpt: null, page: 1, file: { file_id: `file-${id}`, name: `${id}.pdf`, source: 'x' } }))
    mocks.getDatasetSource.mockResolvedValue({ data: new ArrayBuffer(4) })
    await open({ datasetRunId: RUN.run_id })
    const cells = await screen.findAllByRole('gridcell', { name: 'arm, A, Found in source' })
    fireEvent.click(cells[0])
    await waitFor(() => expect(mocks.getDatasetSource).toHaveBeenCalledWith(RUN.run_id, 'p0001', 'file-p0001'))
    fireEvent.click(cells[1])
    await waitFor(() => expect(mocks.getDatasetSource).toHaveBeenCalledWith(RUN.run_id, 'p0002', 'file-p0002'))
    mocks.getDatasetSource.mock.calls.forEach(([, id, file]) => expect(file).toBe(`file-${id}`))
  })

  it('counts cells within the chosen paper and closes the runs menu on a click elsewhere', async () => {
    await open({ datasetRunId: RUN.run_id })
    expect(await screen.findByRole('button', { name: 'All 4' })).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'p0002' } })
    expect(screen.getByRole('button', { name: 'All 0' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Runs' }))
    expect(screen.getByRole('button', { name: 'New dataset' })).toBeInTheDocument()
    fireEvent.pointerDown(screen.getByRole('grid'))
    expect(screen.queryByRole('button', { name: 'New dataset' })).toBeNull()
  })

  it('shortens licences without hiding a statement', () => {
    expect(licenceName('https://creativecommons.org/licenses/by-nc/4.0/')).toBe('CC BY-NC 4.0')
    expect(licenceName('cc-by')).toBe('cc-by')
    expect(licenceName('The copyright holder hereby grants permission to make copies.')).toBe('')
  })

  it('says how many cells an export leaves blank', async () => {
    mocks.exportDataset.mockResolvedValue({ data: new Blob(['x']), headers: {} })
    await open({ datasetRunId: RUN.run_id })
    fireEvent.click(await screen.findByRole('button', { name: 'Export' }))
    expect(screen.getByText(/1 unverified cell will be blank/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(mocks.exportDataset).toHaveBeenCalledWith(RUN.run_id, 'xlsx', false))
  })

  it('never words a status as a judgement of the value', async () => {
    await open({ datasetRunId: RUN.run_id })
    await screen.findByRole('grid')
    expect(document.body.textContent).not.toMatch(/\b(correct|accurate|validated|accuracy|confidence)\b/i)
  })
})
