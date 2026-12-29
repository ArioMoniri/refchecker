import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const getCheckRetractions = vi.hoisted(() => vi.fn())
vi.mock('../../utils/api', () => ({ getCheckRetractions }))
vi.mock('../../utils/tauriBridge', () => ({ openExternal: vi.fn(), isTauri: () => false }))

import RetractionCheck from './RetractionCheck'

const CHECK_ID = 3
const refsWithDoi = [{ doi: '10.1/x' }, { doi: '10.2/y' }]

// Geometry-bearing styles whose constancy across idle↔busy is what stops a reflow.
const geom = (el) => [el.style.height, el.style.minHeight, el.style.borderRadius, el.style.padding, el.style.boxSizing]
const sizerLabels = () => Array.from(document.querySelectorAll('span[aria-hidden="true"]')).map((s) => s.textContent)

beforeEach(() => { getCheckRetractions.mockReset() })

describe('RetractionCheck — R33 styling + R52 idle↔busy stability', () => {
  it('renders as a shared outline pill at rest with the fixed token geometry', () => {
    render(<RetractionCheck checkId={CHECK_ID} references={refsWithDoi} />)
    const pill = screen.getByRole('button')
    expect(pill.style.height).toBe('var(--control-h)')
    expect(pill.style.borderRadius).toBe('var(--control-radius)')
    expect(pill.style.boxSizing).toBe('border-box')
    expect(pill.className).toContain('rc-control')
    // Outline variant fill (not an opaque themed *-bg).
    expect(pill.style.backgroundColor).toBe('var(--outline-fill)')
  })

  it("the button's width/height/radius do not change when clicked — only icon→spinner + label", async () => {
    getCheckRetractions.mockReturnValue(new Promise(() => {})) // stay loading
    render(<RetractionCheck checkId={CHECK_ID} references={refsWithDoi} />)
    const pill = screen.getByRole('button')
    const idleGeom = geom(pill)
    // The longest real label (25 chars) is reserved by the sizer so the label
    // slot is never undersized (no `ch` jump).
    expect(sizerLabels()).toContain('None retracted — re-check')

    fireEvent.click(pill)
    await waitFor(() => expect(pill.querySelector('.animate-spin')).toBeTruthy())
    // R52: geometry byte-for-byte identical busy vs idle; sizer still reserving.
    expect(geom(pill)).toEqual(idleGeom)
    expect(sizerLabels()).toContain('None retracted — re-check')
  })

  it('a clean result recolors the pill to status-success but keeps identical geometry', async () => {
    getCheckRetractions.mockResolvedValue({ data: { results: [{ index: 1, doi: '10.5555/a', status: 'clean' }, { index: 2, doi: '10.5555/b', status: 'clean' }], with_doi: 2 } })
    render(<RetractionCheck checkId={CHECK_ID} references={refsWithDoi} />)
    const pill = screen.getByRole('button')
    const idleGeom = geom(pill)
    fireEvent.click(pill)
    await screen.findByText(/No notices found/i)
    // Color reports status; geometry never changed (R52).
    expect(pill.style.backgroundColor).toBe('var(--status-success-fill)')
    expect(geom(pill)).toEqual(idleGeom)
  })

  it('never reads as clean when no reference could be checked', async () => {
    getCheckRetractions.mockResolvedValue({ data: { results: [{ index: 1, doi: '10.5555/a', status: 'unknown', lookup_failed: 'offline' }, { index: 2, status: 'no_doi' }] } })
    render(<RetractionCheck checkId={CHECK_ID} references={refsWithDoi} />)
    const pill = screen.getByRole('button')
    fireEvent.click(pill)
    expect(await screen.findByText(/No reference could be checked. 0 of 2/)).toHaveTextContent('1 had no DOI or arXiv id · 1 got no answer, run it again')
    expect(pill.style.backgroundColor).toBe('var(--status-warning-fill)')
    expect(pill).toHaveTextContent('Not checked — try again')
  })

  it('is not green when no reference has an identifier', async () => {
    getCheckRetractions.mockResolvedValue({ data: { results: [{ index: 1, status: 'no_doi' }] } })
    render(<RetractionCheck checkId={CHECK_ID} references={refsWithDoi} />)
    const pill = screen.getByRole('button')
    fireEvent.click(pill)
    await screen.findByText(/No reference could be checked/)
    expect(pill.style.backgroundColor).toBe('var(--outline-fill)')
    expect(pill).toHaveTextContent('Not checked — try again')
  })
})

describe('RetractionCheck results', () => {
  const run = async (results) => {
    getCheckRetractions.mockResolvedValue({ data: { results } })
    render(<RetractionCheck checkId={CHECK_ID} references={[{ arxiv_id: '2101.00001' }]} />)
    fireEvent.click(screen.getByRole('button'))
    await screen.findByText(/references looked up/)
    return screen.getByRole('button')
  }
  const notice = (label) => ({ kind: 'x', label, date: '2020-02-03', url: 'https://doi.org/10.5555/n', sources: ['Crossref (Retraction Watch)'] })

  it('lists each kind of notice with its date, link and source', async () => {
    const pill = await run([
      { index: 1, title: 'Imaginary shunts', doi: '10.5555/a', status: 'retracted', acknowledged: true, notices: [notice('Retraction')] },
      { index: 2, title: 'Invented rivers', doi: '10.5555/b', status: 'concern', notices: [notice('Expression of concern')] },
      { index: 3, title: 'Other work', doi: '10.5555/c', status: 'title_differs', record_title: 'Fictional cohort', notices: [notice('Retraction')] },
    ])
    expect(pill.style.backgroundColor).toBe('var(--status-error-fill)')
    expect(pill).toHaveTextContent('1 retracted — re-check')
    expect(screen.getByRole('region', { name: 'Retracted, in full or in part' })).toHaveTextContent('Retraction, 2020-02-03')
    expect(screen.getByRole('region', { name: 'Retracted, in full or in part' })).toHaveTextContent('The reference already says so.')
    expect(screen.getByRole('region', { name: 'Expression of concern' })).toHaveTextContent('Invented rivers')
    expect(screen.getByText('The record is titled: Fictional cohort')).toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: 'Read the notice' })[0]).toHaveAttribute('href', 'https://doi.org/10.5555/n')
  })

  it('is not green when a source did not answer', async () => {
    const pill = await run([
      { index: 1, doi: '10.5555/a', status: 'clean', notices: [] },
      { index: 2, doi: '10.5555/b', status: 'unknown', lookup_failed: 'Crossref: timeout', notices: [] },
      { index: 3, doi: '10.5555/c', status: 'unknown', notices: [] },
      { index: 4, status: 'no_doi', notices: [] },
    ])
    expect(pill).toHaveTextContent('Not all checked — re-check')
    expect(pill.style.backgroundColor).toBe('var(--status-warning-fill)')
    expect(screen.getByText(/1 of 4 references looked up/)).toHaveTextContent('1 had no DOI or arXiv id · 1 not in these sources under this title · 1 got no answer, run it again')
  })

  it('shows the published version of a cited preprint and its notice', async () => {
    const pill = await run([{
      index: 1, title: 'Imaginary shunts', arxiv_id: '2101.00001', status: 'clean', notices: [],
      published: { doi: '10.5555/j', url: 'https://doi.org/10.5555/j', venue: 'J Example Stud', year: 2021, status: 'retracted', notices: [notice('Retraction')] },
    }])
    expect(screen.getByRole('region', { name: 'Cited as a preprint, published since' })).toHaveTextContent('J Example Stud, 2021')
    expect(screen.getByText(/The published version: Retraction/)).toBeInTheDocument()
    expect(pill.style.backgroundColor).toBe('var(--status-warning-fill)')
  })
})
