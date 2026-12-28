import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ verifyReferenceInCheck: vi.fn(), getCheckDetail: vi.fn(), suggestAlternativeReference: vi.fn() }))
vi.mock('../../utils/api', async () => ({ ...await vi.importActual('../../utils/api'), ...api }))
const downloadAsFile = vi.hoisted(() => vi.fn())
vi.mock('../../utils/formatters', async () => ({ ...await vi.importActual('../../utils/formatters'), downloadAsFile }))

import CorrectionsView from './CorrectionsView'
import HealthBadge from './HealthBadge'
import { useCheckStore } from '../../stores/useCheckStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useRecheckStore } from '../../stores/useRecheckStore'
import { useStyleStore } from '../../stores/useStyleStore'
import { withServerRefIds } from '../../utils/referenceIdentity'

const REFS = [
  { index: 1, title: 'A verified study', authors: ['Jane Roe'], year: 2020, status: 'verified' },
  {
    index: 2, title: 'Wrong year study', authors: ['Jane Roe'], year: 2016, venue: 'J Example Stud', status: 'warning',
    warnings: [{ error_type: 'year', error_details: 'Year mismatch:\n cited: 2016\n actual: 2015', cited_value: '2016', actual_value: '2015', ref_year_correct: 2015 }],
  },
  { index: 3, title: 'Nobody found this', authors: ['Sam Noe'], year: 2021, status: 'unverified', errors: [{ error_type: 'unverified', error_details: 'Paper not found by any checker' }] },
  { index: 4, title: 'This one timed out', authors: ['Al Goe'], year: 2022, status: 'unverified', errors: [{ error_type: 'unverified', error_details: 'Verification timed out' }] },
]

/** MainPanel's part: the rows of the selected check, and the score beside them. */
function Results() {
  const check = useHistoryStore((s) => s.selectedCheck)
  const rows = check.results.map((r, index) => ({ ...r, index }))
  return <><HealthBadge references={rows} /><CorrectionsView key={check.id} references={rows} isCheckComplete /></>
}
const card = (title) => within(screen.getByText(new RegExp(`\\] ${title}`)).closest('.rc-card'))
const health = () => screen.getByRole('img', { name: /Citation health/ }).textContent
const yearFixed = { ...REFS[1], year: 2015, status: 'verified', warnings: [] }

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset())
  downloadAsFile.mockReset()
  useCheckStore.setState({ currentCheckId: null, references: [], statusFilter: [], status: 'idle' })
  useStyleStore.setState({ format: 'plaintext', styleOptions: {} })
  useRecheckStore.setState({ running: {}, notStored: {} })
  useHistoryStore.setState({
    selectedCheckId: 7, history: [], detailCache: {},
    selectedCheck: { id: 7, status: 'completed', total_refs: 4, processed_refs: 4, results: withServerRefIds(REFS) },
  })
})

describe('applying corrections', () => {
  it('sends the found value for that reference, and moves the score only when the new check answers', async () => {
    let answer
    api.verifyReferenceInCheck.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    render(<Results />)
    const before = health()
    fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Apply fix' }))

    expect(api.verifyReferenceInCheck).toHaveBeenCalledWith(7, '2', { overrides: expect.objectContaining({ year: 2015, title: 'Wrong year study' }) })
    expect(card('Wrong year study').getByText(/correction applied, checking again/)).toBeInTheDocument()
    expect(health()).toBe(before)

    await act(async () => { answer({ data: { reference: yearFixed } }) })
    expect(card('Wrong year study').getByText(/checked again: verified/)).toBeInTheDocument()
    expect(health()).not.toBe(before)
  })

  it('says "not re-checked", with the reason, when the new check fails', async () => {
    api.verifyReferenceInCheck.mockRejectedValue({ response: { data: { detail: 'Verify failed: no network' } } })
    render(<Results />)
    const before = health()
    fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Apply fix' }))
    expect(await card('Wrong year study').findByText(/not re-checked\. Verify failed: no network/)).toBeInTheDocument()
    expect(health()).toBe(before)
  })

  it('"Apply all visible" leaves references without a correction alone', async () => {
    api.verifyReferenceInCheck.mockResolvedValue({ data: { reference: yearFixed } })
    render(<Results />)
    expect(card('Nobody found this').queryByRole('button', { name: 'Apply fix' })).toBeNull()
    expect(card('Nobody found this').getByText(/nothing to apply/)).toBeInTheDocument()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Apply all visible' })) })
    expect(api.verifyReferenceInCheck.mock.calls.map(([, id]) => id)).toEqual(['2'])
    expect(useHistoryStore.getState().selectedCheck.results.map((r) => r.status)).toEqual(['verified', 'verified', 'unverified', 'unverified'])
    expect(health()).not.toBe('Citation health100%')
  })

  it('keeps the corrected value on screen and in the exported file, and the cited one beside it', async () => {
    api.verifyReferenceInCheck.mockResolvedValue({ data: { reference: yearFixed } })
    render(<Results />)
    await act(async () => { fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Apply fix' })) })
    const [cited, corrected] = [...screen.getByText(/\] Wrong year study/).closest('.rc-card').querySelectorAll('pre')].map((el) => el.textContent)
    expect(cited).toContain('2016')
    expect(corrected).toContain('2015')
    fireEvent.click(screen.getByRole('button', { name: 'Export changed list (1)' }))
    const [content] = downloadAsFile.mock.lastCall
    expect(content).toContain('2015')
    expect(content).not.toContain('2016')
  })

  it('exports an applied correction even when the filter no longer shows it', async () => {
    api.verifyReferenceInCheck.mockResolvedValue({ data: { reference: yearFixed } })
    render(<Results />)
    await act(async () => { fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Apply fix' })) })
    act(() => useCheckStore.setState({ statusFilter: ['unverified'] }))
    fireEvent.click(screen.getByRole('button', { name: 'Export changed list (1)' }))
    expect(downloadAsFile.mock.lastCall[0]).toContain('2015')
  })

  it('Restore brings back the cited values and their verdict, and tells the server', async () => {
    api.verifyReferenceInCheck.mockResolvedValueOnce({ data: { reference: yearFixed } }).mockResolvedValueOnce({ data: { reference: REFS[1] } })
    render(<Results />)
    const before = health()
    await act(async () => { fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Apply fix' })) })
    await act(async () => { fireEvent.click(card('Wrong year study').getByRole('button', { name: /Restore/ })) })
    expect(api.verifyReferenceInCheck).toHaveBeenLastCalledWith(7, '2', { overrides: expect.objectContaining({ year: 2016 }) })
    await waitFor(() => expect(health()).toBe(before))
    expect(useHistoryStore.getState().selectedCheck.results[1]).toMatchObject({ year: 2016, status: 'warning' })
  })
})

describe('a correction accepted in an earlier visit', () => {
  const cited = { title: REFS[1].title, authors: REFS[1].authors, year: 2016, venue: REFS[1].venue, doi: null, arxiv_id: null }

  it('is shown as applied, beside the cited values, and can be restored', async () => {
    useHistoryStore.setState({ selectedCheck: { id: 7, status: 'completed', results: withServerRefIds([REFS[0], { ...yearFixed, cited_before_fix: cited }]) } })
    let answer
    api.verifyReferenceInCheck.mockReturnValue(new Promise((resolve) => { answer = resolve }))
    render(<Results />)
    expect(card('Wrong year study').getByText(/correction applied, checked again: verified/)).toBeInTheDocument()
    const [before, after] = [...screen.getByText(/\] Wrong year study/).closest('.rc-card').querySelectorAll('pre')].map((el) => el.textContent)
    expect(before).toContain('2016')
    expect(after).toContain('2015')

    fireEvent.click(card('Wrong year study').getByRole('button', { name: /Restore/ }))
    expect(api.verifyReferenceInCheck).toHaveBeenCalledWith(7, '2', { overrides: expect.objectContaining({ year: 2016 }) })
    // No verdict is shown for the cited values until the new check answers.
    expect(useHistoryStore.getState().selectedCheck.results[1]).toMatchObject({ year: 2016, status: 'pending' })
    await act(async () => { answer({ data: { reference: REFS[1] } }) })
    expect(useHistoryStore.getState().selectedCheck.results[1]).toMatchObject({ year: 2016, status: 'warning' })
    expect(card('Wrong year study').getByRole('button', { name: 'Apply fix' })).toBeEnabled()
  })
})

describe('while a reference is being checked again', () => {
  // Every request waits until the test answers it.
  let answers
  beforeEach(() => {
    answers = []
    api.verifyReferenceInCheck.mockImplementation(() => new Promise((resolve) => { answers.push((reference) => resolve({ data: { reference } })) }))
  })
  const apply = () => fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Apply fix' }))
  const stored = () => useHistoryStore.getState()

  it('the answer goes to the check it was asked for, not to the one now open', async () => {
    const own = stored().selectedCheck
    const other = { id: 8, status: 'cancelled', results: withServerRefIds([{ index: 1, title: 'Other one' }, { index: 2, title: 'Other two', status: 'pending' }]) }
    useHistoryStore.setState({ history: [own, other], detailCache: { 7: { check: own }, 8: { check: other } } })
    render(<Results />)
    apply()
    act(() => useHistoryStore.setState({ selectedCheckId: 8, selectedCheck: other }))
    await act(async () => { answers[0](yearFixed) })

    expect(stored().selectedCheck).toEqual(other)
    expect(stored().history[1]).toEqual(other)
    expect(stored().detailCache[8]).toEqual({ check: other })
    // Check 7 has the answer, and its cached copy from before is gone.
    expect(stored().history[0].results[1]).toMatchObject({ year: 2015, status: 'verified' })
    expect(stored().detailCache[7]).toBeUndefined()
  })

  it('nothing can cross it: not Reset, not Restore, not after opening another check and coming back', async () => {
    render(<Results />)
    apply()
    const locked = () => {
      expect(screen.getByRole('button', { name: 'Apply all visible' })).toBeDisabled()
      expect(screen.getByRole('button', { name: 'Reset decisions' })).toBeDisabled()
      for (const name of ['Apply fix', "Don't apply", 'Edit']) expect(card('Wrong year study').getByRole('button', { name })).toBeDisabled()
    }
    locked()
    expect(card('Wrong year study').getByRole('button', { name: /Restore/ })).toBeDisabled()

    const own = stored().selectedCheck
    act(() => useHistoryStore.setState({ selectedCheckId: 8, selectedCheck: { id: 8, results: [] } }))
    act(() => useHistoryStore.setState({ selectedCheckId: 7, selectedCheck: own }))
    locked()
    expect(card('Wrong year study').getByText(/checking again/)).toBeInTheDocument()
  })

  it('Reset waits for the answer, then restores the cited values, and no fix can cross the restoring request', async () => {
    render(<Results />)
    apply()
    await act(async () => { answers[0](yearFixed) })
    fireEvent.click(screen.getByRole('button', { name: 'Reset decisions' }))
    expect(stored().selectedCheck.results[1]).toMatchObject({ year: 2016, status: 'warning' })
    expect(card('Wrong year study').getByRole('button', { name: 'Apply fix' })).toBeDisabled()
    await act(async () => { answers[1](REFS[1]) })
    expect(stored().selectedCheck.results[1]).toMatchObject({ year: 2016, status: 'warning' })
    expect(card('Wrong year study').getByRole('button', { name: 'Apply fix' })).toBeEnabled()
    expect(api.verifyReferenceInCheck).toHaveBeenCalledTimes(2)
  })

  it('"Apply all visible" holds the rows still waiting for their turn, too', async () => {
    const many = Array.from({ length: 6 }, (_, i) => ({ ...REFS[1], index: i + 1, title: `Queued study ${i + 1}` }))
    useHistoryStore.setState({ selectedCheck: { id: 7, status: 'completed', results: withServerRefIds(many) } })
    render(<Results />)
    fireEvent.click(screen.getByRole('button', { name: 'Apply all visible' }))
    expect(api.verifyReferenceInCheck).toHaveBeenCalledTimes(4)
    expect(card('Queued study 6').getByRole('button', { name: "Don't apply" })).toBeDisabled()
    for (let i = 0; i < 6; i += 1) await act(async () => { answers[i]({ ...many[i], year: 2015, status: 'verified', warnings: [] }) })
    expect(api.verifyReferenceInCheck).toHaveBeenCalledTimes(6)
    expect(screen.getByRole('button', { name: 'Reset decisions' })).toBeEnabled()
  })

  it('an edit made after a fix keeps the way back to the cited values', async () => {
    render(<Results />)
    apply()
    await act(async () => { answers[0](yearFixed) })
    fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Edit' }))
    fireEvent.click(card('Wrong year study').getByRole('button', { name: 'Save edit' }))
    fireEvent.click(card('Wrong year study').getByRole('button', { name: /Restore/ }))
    expect(stored().selectedCheck.results[1]).toMatchObject({ year: 2016, status: 'warning' })
    expect(api.verifyReferenceInCheck).toHaveBeenLastCalledWith(7, '2', { overrides: expect.objectContaining({ year: 2016 }) })
  })
})

it('numbers references as the References tab does and prints no unverified reason in red', () => {
  render(<Results />)
  expect(screen.getByText(/\[2\] Wrong year study/)).toBeInTheDocument()
  const reason = screen.getByText('Verification timed out')
  expect(reason.closest('[style*="--color-error"]')).toBeNull()
})
