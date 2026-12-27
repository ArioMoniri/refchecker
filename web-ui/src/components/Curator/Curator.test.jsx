import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import CuratorWorkspace from './CuratorWorkspace'
import { useCuratorStore } from '../../stores/useCuratorStore'
import { buildSchema, columnName, countCells, newField, parseAllowed, parseIdentifiers, sortFiles, tableLines, usageText } from './model'
import { buildPaperList } from './PaperPicker'
import { computeHighlights } from '../MainPanel/NativePdfViewer'

const mocks = vi.hoisted(() => Object.fromEntries([
  'listCurationRuns', 'cancelCurationRun', 'deleteCurationRun', 'startFullText', 'getFullText', 'downloadFullText',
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
  summary: { status: 'completed', reason: '', papers: 2, rows: 2, paper_states: { done: 1, partly_read: 0, failed: 0, no_text: 1, cancelled: 0, queued: 0 },
    cells: { verified: 3, unverified: 1, conflict: 0, not_found: 0, not_processed: 0 }, usage: { calls: 1, input_tokens: 100, output_tokens: 20, cost_usd: null, calls_without_tokens: 0 } },
}
const evidence = (overrides = {}) => ({ data: {
  cell: { ...ROWS[0].cells.dose, field: 'dose', source_string: '<1.5', context: 'row: A; column: Dose (mg)', notes: [], conversion: {}, block_id: 'T1', part: 'cell', page: null, sheet: 'S', address: 'B2' },
  file: { file_id: 'f', name: 'doses.xlsx', source: 'Supplied by the user', license: '', url: '' }, page: null, rects: [], value_rects: [], note: '', can_show_pdf: false,
  excerpt: { kind: 'table', sheet: 'S', columns: ['A', 'B'], rows_total: 2, rows: [{ label: '2', cells: [{ text: 'A' }, { text: '<1.5', target: true }] }] }, ...overrides,
} })

const open = async (state) => {
  render(<><button id="curator-open">entry</button><CuratorWorkspace /></>)
  act(() => useCuratorStore.setState({ isOpen: true, draft: null, datasetRunId: null, fullTextRunId: null, tab: 'datasets', ...state }))
}

beforeEach(() => {
  vi.clearAllMocks()
  act(() => useCuratorStore.setState({ isOpen: false, tab: 'fulltext', draft: null, datasetRunId: null, fullTextRunId: null }))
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
      result(3, 'needs_confirmation', 'Candidates found, not confirmed.', { candidates: [{ title: 'A title', authors: ['Roe J'], year: 2021, spec: 'doi:10.5555/c' }] })] } } })
    await open({ tab: 'fulltext' })
    fireEvent.change(screen.getByLabelText('Papers'), { target: { value: '10.5555/1\n10.5555/1' } })
    expect(screen.getByText(/1 duplicate will be left out/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Find full text' }))
    expect(await screen.findByText('No open copy found')).toBeInTheDocument()
    expect(mocks.startFullText.mock.calls[0][0].get('identifiers')).toBe('10.5555/1')
    expect(screen.getByText('Could not check')).toBeInTheDocument()
    fireEvent.click(screen.getAllByRole('button', { name: 'Show steps' })[0])
    expect(screen.getByText(/no arXiv ID for this paper/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Use this paper' }))
    await waitFor(() => expect(mocks.startFullText).toHaveBeenCalledTimes(2))
    expect(mocks.startFullText.mock.calls[1][0].get('identifiers')).toBe('doi:10.5555/c')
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
