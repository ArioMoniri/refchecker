import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getCheckDetail: vi.fn(),
  removeReferenceFromCheck: vi.fn(),
  verifyReferenceInCheck: vi.fn(),
  suggestAlternativeReference: vi.fn(),
  addReferenceToCheck: vi.fn(),
}))
vi.mock('../../utils/api', async () => ({ ...await vi.importActual('../../utils/api'), ...api }))

import ReferenceList from './ReferenceList'
import { useCheckStore } from '../../stores/useCheckStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useStyleStore } from '../../stores/useStyleStore'
import { withServerRefIds } from '../../utils/referenceIdentity'

const stored = (n) => Array.from({ length: n }, (_, i) => ({
  index: i + 1, title: `Example study ${i + 1}`, authors: ['Jane Roe'], status: 'verified', errors: [], warnings: [],
}))
// What MainPanel passes for a check opened from history.
const shown = (results) => withServerRefIds(results).map((r, index) => ({ ...r, index }))
const row = (container, i) => within(container.querySelectorAll('[data-reference-row]')[i])

function open(results) {
  const check = { id: 7, status: 'completed', results: withServerRefIds(results) }
  useHistoryStore.setState({ selectedCheckId: 7, selectedCheck: check, history: [], detailCache: {} })
  return render(<ReferenceList references={shown(results)} isCheckComplete runStatus="completed" />)
}

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset())
  api.getCheckDetail.mockResolvedValue({ data: { id: 7, status: 'completed', results: [] } })
  useCheckStore.setState({ currentCheckId: null, references: [], statusFilter: [], status: 'idle' })
  useHistoryStore.setState({ selectedCheckId: null, selectedCheck: null })
  useStyleStore.setState({ format: 'plaintext' })
})

describe('references nobody checked', () => {
  const mixed = [
    { index: 0, title: 'Example study 1', status: 'verified' },
    { index: 1, title: 'Example study 2', status: 'pending' },
    { index: 2, title: 'Example study 3', status: 'checking' },
    { index: 3, title: 'Example study 4', status: 'cancelled' },
  ]

  it.each(['cancelled', 'error'])('read "Not checked" after a run that ended as %s', (runStatus) => {
    const { container } = render(<ReferenceList references={mixed} isCheckComplete runStatus={runStatus} />)
    expect([...container.querySelectorAll('.rc-ref-verdict')].map((el) => el.textContent))
      .toEqual(['Verified', 'Not checked', 'Not checked', 'Not checked'])
    expect(container.querySelector('.animate-spin')).toBeNull()
  })

  it.each([undefined, null, '', 'weird_new', '__proto__', 'constructor', 'checked'])('status %s reads "Unknown"', (status) => {
    const { container } = render(<ReferenceList references={[{ index: 0, title: 'Example study', status }]} isCheckComplete />)
    expect(container.querySelector('.rc-ref-verdict')).toHaveTextContent('Unknown')
  })
})

describe('an empty list', () => {
  it.each([
    ['completed', 'No references found in this document'],
    ['cancelled', 'This check was stopped'],
    ['error', 'This check failed'],
  ])('after a %s run says "%s"', (runStatus, title) => {
    render(<ReferenceList references={[]} isCheckComplete runStatus={runStatus} />)
    expect(screen.getByText(title)).toBeInTheDocument()
    expect(screen.queryAllByText(/produced zero references/)).toHaveLength(runStatus === 'completed' ? 1 : 0)
  })
})

describe('row actions', () => {
  it('name the reference by the number the server gave it', async () => {
    api.removeReferenceFromCheck.mockResolvedValue({ data: { removed: true } })
    // Reference 3 was removed before: row 4 is number 5 on the server.
    const { container } = open(stored(5).filter((r) => r.index !== 3))
    fireEvent.click(row(container, 3).getByRole('button', { name: 'Remove' }))
    await waitFor(() => expect(api.removeReferenceFromCheck).toHaveBeenCalledWith(7, '5'))
    expect(useHistoryStore.getState().selectedCheck.results).toBeDefined()
    expect(await screen.findByText('Removed (1)')).toBeInTheDocument()
  })

  it('name a live row by its 1-based number', async () => {
    api.verifyReferenceInCheck.mockResolvedValue({ data: {} })
    useHistoryStore.setState({ selectedCheckId: 7, selectedCheck: { id: 7, status: 'completed', results: [] } })
    const live = stored(3).map((r, index) => ({ ...r, index }))
    const { container } = render(<ReferenceList references={live} isCheckComplete />)
    fireEvent.click(row(container, 1).getByRole('button', { name: 'Re-verify' }))
    await waitFor(() => expect(api.verifyReferenceInCheck).toHaveBeenCalledWith(7, '2'))
  })

  it('leave the live list of another check alone', async () => {
    api.removeReferenceFromCheck.mockResolvedValue({ data: {} })
    useCheckStore.setState({ currentCheckId: 99, references: stored(3).map((r, index) => ({ ...r, index })) })
    const { container } = open(stored(3))
    await act(async () => { fireEvent.click(row(container, 1).getByRole('button', { name: 'Remove' })) })
    expect(useCheckStore.getState().references).toHaveLength(3)
  })

  it('show a failure in the row that was clicked', async () => {
    api.suggestAlternativeReference.mockRejectedValue({ response: { data: { detail: 'Lookup failed: rate limited' } } })
    const { container } = open(stored(3))
    fireEvent.click(row(container, 2).getByRole('button', { name: 'Suggest alternative' }))
    expect(await row(container, 2).findByRole('alert')).toHaveTextContent('Lookup failed: rate limited')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
  })

  it('show suggestions in that row, under the number on the card', async () => {
    api.suggestAlternativeReference.mockResolvedValue({ data: { candidates: [] } })
    const { container } = open(stored(3))
    fireEvent.click(row(container, 1).getByRole('button', { name: 'Suggest alternative' }))
    const panel = await row(container, 1).findByRole('region', { name: 'Suggested alternatives for reference 2' })
    expect(panel).toHaveFocus()
  })
})

describe('what a card must not hide or break', () => {
  it('names a difference the citation style allows, with both values', () => {
    useStyleStore.setState({ format: 'vancouver' })
    render(<ReferenceList isCheckComplete references={[{
      index: 0, title: 'Example study', venue: 'J Example Stud', status: 'warning', errors: [],
      warnings: [{ error_type: 'venue', error_details: 'Venue mismatch', cited_value: 'J Example Stud', actual_value: 'Journal of Example Studies' }],
    }]} />)
    expect(screen.getByText(/Not counted in Vancouver/)).toHaveTextContent('Cited “J Example Stud”, found “Journal of Example Studies”')
  })

  it('draws the other references when one cannot be drawn', () => {
    const quiet = vi.spyOn(console, 'error').mockImplementation(() => {})
    const { container } = render(<ReferenceList isCheckComplete references={[
      { index: 0, title: 'Example study 1', status: 'verified' },
      { index: 1, title: 'Example study 2', status: 'verified', venue: { name: 'an object' } },
      { index: 2, title: 'Example study 3', status: 'error', errors: [{ error_type: 'year', error_details: 2016 }] },
    ]} />)
    expect(row(container, 1).getByRole('alert')).toHaveTextContent('Reference 2 could not be shown')
    expect(row(container, 0).getByText('Verified')).toBeInTheDocument()
    expect(row(container, 2).getByText('2016')).toBeInTheDocument()
    quiet.mockRestore()
  })

  it('keeps a fourth line of a mismatch message', () => {
    render(<ReferenceList isCheckComplete references={[{
      index: 0, title: 'Example study', status: 'error',
      errors: [{ error_type: 'author', error_details: 'Author mismatch:\n cited: a\n actual: b\n note: third extra line' }],
    }]} />)
    expect(screen.getByText(/note: third extra line/)).toBeInTheDocument()
  })
})

it('says that references were not asked for, not that none were found, after an AI-only run', () => {
  render(<ReferenceList references={[]} isCheckComplete runStatus="completed" aiOnly />)
  expect(screen.getByText('References were not checked')).toBeInTheDocument()
  expect(screen.getByText(/result is in the AI-text panel above/)).toBeInTheDocument()
  expect(screen.queryByText(/No references found/)).toBeNull()
})
