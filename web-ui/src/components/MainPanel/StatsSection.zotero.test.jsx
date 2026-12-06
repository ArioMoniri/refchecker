import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import StatsSection from './StatsSection'
import { downloadAsFile } from '../../utils/formatters'
import { sendReferencesToZotero } from '../../utils/api'

// "Send to Zotero" (Export menu). The button maps the CORRECTED bibliography to
// Zotero items, hands them to the backend relay, and falls back to an RIS
// download of the same entries when no Zotero is reachable.

vi.mock('../../utils/formatters', async () => ({
  ...await vi.importActual('../../utils/formatters'),
  downloadAsFile: vi.fn(),
}))

vi.mock('../../utils/api', () => ({
  sendReferencesToZotero: vi.fn(),
}))

vi.mock('../../utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}))

vi.mock('animejs', () => ({
  default: (opts) => {
    if (opts && typeof opts.update === 'function') opts.update()
    if (opts && typeof opts.complete === 'function') opts.complete()
    return { pause: vi.fn() }
  },
}))

vi.mock('../../stores/useCheckStore', () => {
  const state = { statusFilter: [], setStatusFilter: vi.fn() }
  const useCheckStore = (selector) => selector ? selector(state) : state
  useCheckStore.getState = () => state
  return { useCheckStore }
})

vi.mock('../Modals/ShareAnimationCanvas', () => ({
  default: () => <div data-testid="stats-video" />,
}))

const REFERENCES = [
  {
    title: 'Wrong year paper', authors: ['Jane Smith'], year: 2020, venue: 'Nature',
    status: 'error',
    errors: [{ error_type: 'year', ref_year_correct: 2024, error_details: 'Year mismatch' }],
    warnings: [],
  },
  { title: 'Clean paper', authors: ['John Doe'], year: 2019, status: 'verified', errors: [], warnings: [] },
]

const renderAndSend = (props = {}) => {
  render(<StatsSection stats={{ total_refs: 2, processed_refs: 2 }} isComplete
    paperTitle="Zotero paper" references={REFERENCES} {...props} />)
  fireEvent.click(screen.getByTitle('Export results'))
  fireEvent.click(screen.getByText(/Send to Zotero/))
}

describe('StatsSection "Send to Zotero"', () => {
  beforeEach(() => {
    vi.mocked(downloadAsFile).mockClear()
    vi.mocked(sendReferencesToZotero).mockReset()
  })

  it('sends the corrected bibliography and reports success without downloading', async () => {
    vi.mocked(sendReferencesToZotero).mockResolvedValue({
      data: { ok: true, sent: 2, connector_available: true, detail: 'Sent 2 references to Zotero.' },
    })
    renderAndSend()

    await waitFor(() => expect(screen.getByText('Sent 2 references to Zotero.')).toBeTruthy())
    const items = vi.mocked(sendReferencesToZotero).mock.calls[0][0]
    expect(items).toHaveLength(2)
    expect(items[0].title).toBe('Wrong year paper')
    // The verifier's year, never the wrong as-cited one — even though the
    // "What to export" selector is still on its as-cited default.
    expect(items[0].date).toBe('2024')
    expect(downloadAsFile).not.toHaveBeenCalled()
  })

  it('falls back to an RIS download of the same corrected entries when Zotero is not running', async () => {
    vi.mocked(sendReferencesToZotero).mockResolvedValue({
      data: { ok: false, sent: 0, connector_available: false, detail: "Zotero isn't running on this machine." },
    })
    renderAndSend()

    await waitFor(() => expect(downloadAsFile).toHaveBeenCalledTimes(1))
    const [content, filename] = vi.mocked(downloadAsFile).mock.lastCall
    expect(filename).toMatch(/\.ris$/)
    expect(content).toContain('TI  - Wrong year paper')
    expect(content).toContain('PY  - 2024')
    expect(content).not.toContain('PY  - 2020')
    expect(screen.getByText(/Zotero not detected/)).toBeTruthy()
  })

  it('falls back to RIS when the relay endpoint is unreachable (older backend)', async () => {
    vi.mocked(sendReferencesToZotero).mockRejectedValue(new Error('Network Error'))
    renderAndSend()

    await waitFor(() => expect(downloadAsFile).toHaveBeenCalledTimes(1))
    expect(vi.mocked(downloadAsFile).mock.lastCall[1]).toMatch(/\.ris$/)
  })

  it('surfaces a connector rejection and still downloads the RIS', async () => {
    vi.mocked(sendReferencesToZotero).mockResolvedValue({
      data: { ok: false, sent: 0, connector_available: true, detail: 'Zotero rejected the save (HTTP 400).' },
    })
    renderAndSend()

    await waitFor(() => expect(screen.getByText(/Zotero rejected the save \(HTTP 400\)/)).toBeTruthy())
    expect(downloadAsFile).toHaveBeenCalledTimes(1)
  })

  it('does not call the relay when there is nothing to send', async () => {
    renderAndSend({ references: [], stats: { total_refs: 0 } })

    await waitFor(() => expect(screen.getByText('No references to send.')).toBeTruthy())
    expect(sendReferencesToZotero).not.toHaveBeenCalled()
    expect(downloadAsFile).not.toHaveBeenCalled()
  })
})
