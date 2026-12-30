import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ResearchRunForm from './ResearchRunForm'

const mocks = vi.hoisted(() => ({
  startResearchRun: vi.fn(),
  collectLlmRequestFields: vi.fn(),
}))

vi.mock('../../utils/api', () => ({ startResearchRun: mocks.startResearchRun }))
vi.mock('../../utils/llmRequestFields', async (importOriginal) => ({
  ...(await importOriginal()),
  collectLlmRequestFields: mocks.collectLlmRequestFields,
}))

describe('ResearchRunForm', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.collectLlmRequestFields.mockReturnValue({
      fields: { use_llm: true, llm_provider: 'openai', api_key: 'mine', semantic_scholar_api_key: null },
    })
  })

  it('counts pasted identifiers and starts a run with the options', async () => {
    const onStarted = vi.fn()
    mocks.startResearchRun.mockResolvedValue({ data: { run_id: 'a'.repeat(32), status: 'queued' } })
    render(<ResearchRunForm initialIdentifiers={'2401.12345\n'} onStarted={onStarted} />)

    fireEvent.change(screen.getByLabelText('Paper list'), { target: { value: '2401.12345\ndoi:10.1/x\n# note' } })
    expect(screen.getByText('2 papers')).toBeInTheDocument()

    fireEvent.click(screen.getByLabelText(/Deterministic mode/))
    fireEvent.change(screen.getByLabelText('Sample N papers'), { target: { value: '1' } })
    fireEvent.change(screen.getByLabelText('Stratify by column'), { target: { value: 'venue' } })
    fireEvent.change(screen.getByLabelText('Contact e-mail (optional)'), { target: { value: 'me@example.org' } })
    fireEvent.change(screen.getByLabelText('NCBI API key (optional)'), { target: { value: 'ncbi' } })
    fireEvent.change(screen.getByLabelText('Not-found minimum sources'), { target: { value: '2' } })
    fireEvent.change(screen.getByLabelText('Sources that count toward K (optional)'),
      { target: { value: 'crossref,pubmed' } })
    fireEvent.click(screen.getByRole('button', { name: /Start research export \(2 papers\)/ }))

    await waitFor(() => expect(onStarted).toHaveBeenCalledWith({ run_id: 'a'.repeat(32), status: 'queued' }))
    const body = mocks.startResearchRun.mock.calls[0][0]
    expect(body.get('identifiers')).toContain('doi:10.1/x')
    expect(body.get('no_llm')).toBe('true')
    expect(body.get('sample')).toBe('1')
    expect(body.get('sample_stratify_by')).toBe('venue')
    expect(body.get('contact_email')).toBe('me@example.org')
    expect(body.get('ncbi_api_key')).toBe('ncbi')
    expect(body.get('not_found_min_sources')).toBe('2')
    expect(body.get('not_found_sources')).toBe('crossref,pubmed')
    // Deterministic mode: the user's LLM key is not sent.
    expect(body.has('api_key')).toBe(false)
    // Credentials are cleared after the run starts.
    expect(screen.getByLabelText('NCBI API key (optional)')).toHaveValue('')
    expect(screen.getByLabelText('Contact e-mail (optional)')).toHaveValue('')
  })

  it('sends --retry-indeterminate and the Semantic Scholar pace', async () => {
    mocks.startResearchRun.mockResolvedValue({ data: { run_id: 'b'.repeat(32), status: 'queued' } })
    render(<ResearchRunForm initialIdentifiers={'doi:10.1000/x\n'} />)

    fireEvent.click(screen.getByLabelText(/Show progress only/))
    fireEvent.click(screen.getByLabelText(/Retry indeterminate references/))
    fireEvent.change(screen.getByLabelText('Semantic Scholar requests per second (optional)'), { target: { value: '0.5' } })
    fireEvent.change(screen.getByLabelText('Semantic Scholar attempts per request (optional)'), { target: { value: '8' } })
    fireEvent.click(screen.getByRole('button', { name: /Start research export/ }))

    await waitFor(() => expect(mocks.startResearchRun).toHaveBeenCalled())
    const body = mocks.startResearchRun.mock.calls[0][0]
    expect(body.get('retry_indeterminate')).toBe('true')
    expect(body.get('s2_rps')).toBe('0.5')
    expect(body.get('s2_max_attempts')).toBe('8')
    expect(body.get('progress_only')).toBe('true')
  })

  it('rejects a Semantic Scholar rate that is not positive', async () => {
    render(<ResearchRunForm initialIdentifiers={'doi:10.1000/x\n'} />)
    fireEvent.change(screen.getByLabelText('Semantic Scholar requests per second (optional)'), { target: { value: '0' } })
    fireEvent.click(screen.getByRole('button', { name: /Start research export/ }))
    expect(await screen.findByText(/requests per second must be greater than 0/)).toBeInTheDocument()
    expect(mocks.startResearchRun).not.toHaveBeenCalled()
  })

  it('rejects a paper list of the wrong type', () => {
    render(<ResearchRunForm />)
    const input = screen.getByTestId('research-paper-list-input')
    fireEvent.change(input, { target: { files: [new File(['x'], 'list.pdf', { type: 'application/pdf' })] } })
    expect(screen.getByRole('alert')).toHaveTextContent('.txt, .csv or .tsv')
  })

  it('uploads a CSV list and shows server errors', async () => {
    mocks.startResearchRun.mockRejectedValue({ response: { data: { detail: 'Unsupported paper identifier(s): /etc/passwd' } } })
    render(<ResearchRunForm />)
    const input = screen.getByTestId('research-paper-list-input')
    fireEvent.change(input, { target: { files: [new File(['id\n/etc/passwd\n'], 'list.csv', { type: 'text/csv' })] } })
    expect(screen.getByText('list.csv')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Start research export' }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('Unsupported paper identifier'))
    expect(mocks.startResearchRun.mock.calls[0][0].get('paper_list')).toBeInstanceOf(File)
    expect(mocks.startResearchRun.mock.calls[0][0].get('api_key')).toBe('mine')
  })

  it('always shows that flags are candidates, not findings', () => {
    render(<ResearchRunForm />)
    expect(screen.getByText(/candidates for manual review, not findings/)).toBeInTheDocument()
  })
})
