import { render, cleanup, screen, fireEvent, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

// The share dialog's report options (which sections to include, and whether to
// add suggested corrections) were only ever applied to the DOWNLOAD. Both
// publish paths — "Publish to web" and "Quick link" — called publishCheck with
// nothing but the adapter/token, so the server re-rendered the full default
// report. A user who unchecked "AI-text detection" and published a link still
// published the AI section. Nothing reported the discrepancy.

vi.mock('./ShareAnimationCanvas', () => ({
  default: () => <div data-testid="share-video" />,
}))

vi.mock('../../utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}))

const publishCheck = vi.fn(() => Promise.resolve({ data: { url: 'https://example.com/r' } }))
const exportCheckFile = vi.fn(() => Promise.resolve({ data: new Blob(['x']) }))
vi.mock('../../utils/api', () => ({
  exportCheckFile: (...a) => exportCheckFile(...a),
  exportBatchFile: vi.fn(),
  publishCheck: (...a) => publishCheck(...a),
}))

const checkState = { references: [], aiDetection: null, stats: {} }
vi.mock('../../stores/useCheckStore', () => {
  const useCheckStore = (selector) => (selector ? selector(checkState) : checkState)
  useCheckStore.getState = () => checkState
  return { useCheckStore }
})

let historyState = { selectedCheck: null }
vi.mock('../../stores/useHistoryStore', () => {
  const useHistoryStore = (selector) => (selector ? selector(historyState) : historyState)
  useHistoryStore.getState = () => historyState
  return { useHistoryStore }
})

let styleState = { format: 'ieee' }
vi.mock('../../stores/useStyleStore', () => {
  const useStyleStore = (selector) => (selector ? selector(styleState) : styleState)
  useStyleStore.getState = () => styleState
  return { useStyleStore }
})

import ShareModal from './ShareModal'

const references = [
  { status: 'verified', errors: [], warnings: [] },
  { status: 'error', errors: [{ error_type: 'author', message: 'author mismatch' }], warnings: [] },
]

beforeEach(() => {
  historyState = {
    selectedCheck: {
      status: 'completed',
      references,
      ai_detection: { band: 'high', overall_score: 0.9 },
    },
  }
  styleState = { format: 'ieee' }
})

afterEach(() => {
  cleanup()
  vi.clearAllMocks()
})

const open = () => render(<ShareModal checkId={42} title="Parity Paper" onClose={() => {}} />)

const uncheck = (label) => {
  const box = screen.getByLabelText(label, { exact: false })
  fireEvent.click(box)
}

const quickLink = async () => {
  fireEvent.click(screen.getByText('Quick link'))
  fireEvent.click(await screen.findByRole('button', { name: 'Upload and get link' }))
}

it('uploads nothing to the public host until the reader agrees', async () => {
  open()
  fireEvent.click(screen.getByText('Quick link'))
  expect(await screen.findByText(/tmpfiles.org/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
  await waitFor(() => expect(screen.queryByText(/tmpfiles.org/)).toBeNull())
  expect(publishCheck).not.toHaveBeenCalled()
})

it('sends nothing when every section is off: the server would read that as everything', () => {
  open()
  for (const label of ['Summary & verdict', 'AI-text detection', 'Issues to address', 'Full reference list']) uncheck(label)
  expect(screen.getByRole('button', { name: /^Download/ })).toBeDisabled()
  expect(screen.getByRole('button', { name: 'Quick link' })).toBeDisabled()
  expect(screen.getByText(/Choose at least one section/)).toBeInTheDocument()
})

it("shows the server's reason when a download fails, though it arrives as a file", async () => {
  exportCheckFile.mockRejectedValueOnce({ message: 'Request failed', response: { status: 501, data: new Blob([JSON.stringify({ detail: 'No PDF engine is installed.' })]) } })
  open()
  fireEvent.click(screen.getByRole('button', { name: /^Download/ }))
  expect(await screen.findByRole('alert')).toHaveTextContent('The report could not be made. No PDF engine is installed.')
})

describe('publish paths carry the dialog’s report options', () => {
  it('quick link sends the selected sections', async () => {
    open()
    uncheck('AI-text detection')
    await quickLink()

    await waitFor(() => expect(publishCheck).toHaveBeenCalled())
    const [, opts] = publishCheck.mock.calls[0]
    expect(opts.adapter).toBe('quick_link')
    expect(opts.include).toBeTruthy()
    expect(opts.include.split(',')).not.toContain('ai')
    expect(opts.include.split(',')).toContain('references')
  })

  it('publish to web sends the selected sections and the corrections flag', async () => {
    open()
    uncheck('Full reference list')
    uncheck('Include suggested corrections')
    fireEvent.click(screen.getByText('Publish to GitHub'))
    fireEvent.change(screen.getByPlaceholderText(/GitHub token/i), { target: { value: 'tok' } })
    fireEvent.click(screen.getByText('Publish & get link'))

    await waitFor(() => expect(publishCheck).toHaveBeenCalled())
    const [, opts] = publishCheck.mock.calls[0]
    expect(opts.adapter).toBe('github_gist')
    expect(opts.corrections).toBe(true)
    expect(opts.include.split(',')).not.toContain('references')
  })

  it('publishes the same canonical summary the download uses', async () => {
    open()
    await quickLink()
    await waitFor(() => expect(publishCheck).toHaveBeenCalled())
    const publishSummary = publishCheck.mock.calls[0][1].summary

    fireEvent.click(screen.getByText(/^Download/))
    await waitFor(() => expect(exportCheckFile).toHaveBeenCalled())
    const downloadSummary = exportCheckFile.mock.calls[0][1].summary

    // Same numbers in the published link as in the downloaded file — otherwise
    // a shared report disagrees with the badge the user is looking at.
    expect(publishSummary).toEqual(downloadSummary)
    expect(publishSummary).toBeTruthy()
  })
})

// Report-vs-UI drift: the app hides style-conforming / cosmetic false positives
// (filterIssuesForStyle), but the report was rendered server-side from the raw
// stored findings, so a suppressed issue re-surfaced only in the file. The
// dialog now hands over the findings it is actually showing, per reference.
describe('exports carry the findings the app is showing', () => {
  const cosmeticYear = {
    error_type: 'year', error_details: 'Year mismatch', cited_value: '2020', actual_value: '2020',
  }
  const realAuthor = {
    error_type: 'author',
    error_details: 'Author 1 mismatch:\n cited: Jane Smith\n actual: John Doe',
  }
  const venueWarning = { warning_type: 'venue', warning_details: 'Venue could not be confirmed' }

  beforeEach(() => {
    historyState = {
      selectedCheck: {
        status: 'completed',
        references: [
          { status: 'verified', errors: [], warnings: [] },
          { status: 'error', year: '2020', errors: [cosmeticYear, realAuthor], warnings: [venueWarning] },
        ],
      },
    }
  })

  const expected = [
    { errors: [], warnings: [] },
    {
      errors: [{ error_type: 'author', error_details: realAuthor.error_details }],
      warnings: [{ error_type: 'venue', error_details: 'Venue could not be confirmed' }],
    },
  ]

  it('download sends one keep-list per reference, without the suppressed issue', async () => {
    open()
    fireEvent.click(screen.getByText(/^Download/))
    await waitFor(() => expect(exportCheckFile).toHaveBeenCalled())
    expect(exportCheckFile.mock.calls[0][1].filteredRefs).toEqual(expected)
  })

  it('both publish paths send the same keep-list as the download', async () => {
    open()
    await quickLink()
    await waitFor(() => expect(publishCheck).toHaveBeenCalled())
    expect(publishCheck.mock.calls[0][1].filteredRefs).toEqual(expected)
  })
})
