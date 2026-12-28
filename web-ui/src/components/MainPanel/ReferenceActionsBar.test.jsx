import { useState } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const resolveDoi = vi.hoisted(() => vi.fn())
vi.mock('../../utils/api', () => ({ resolveDoi }))

import { AddReferencePanel, SuggestAltPanel } from './ReferenceActionsBar'
import RemovedRefsStrip from './RemovedRefsStrip'

const EMPTY = { title: '', authors: '', year: '', venue: '', doi: '', arxiv_id: '' }
function Panel({ onSave }) {
  const [newRef, setNewRef] = useState(EMPTY)
  return <AddReferencePanel newRef={newRef} setNewRef={setNewRef} onSave={onSave} onCancel={() => {}} />
}
const type = (name, value) => fireEvent.change(screen.getByRole('textbox', { name }), { target: { value } })
const addButton = () => screen.getByRole('button', { name: 'Add to this check' })
const record = { doi: '10.5555/a', title: 'Study A', authors: ['Roe, J.', 'Doe, A.'], year: 2020, venue: 'J Example Stud' }

beforeEach(() => resolveDoi.mockReset())

describe('AddReferencePanel', () => {
  it('sends the looked-up record whole: names as they are, and the venue', async () => {
    resolveDoi.mockResolvedValue({ data: record })
    const onSave = vi.fn()
    render(<Panel onSave={onSave} />)
    expect(addButton()).toBeDisabled()
    type('DOI', '10.5555/a')
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Resolve' })) })
    fireEvent.click(addButton())
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ ...record }))
  })

  it('drops the record when the DOI is changed after the lookup', async () => {
    resolveDoi.mockResolvedValue({ data: record })
    const onSave = vi.fn()
    render(<Panel onSave={onSave} />)
    type('DOI', '10.5555/a')
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Resolve' })) })
    expect(screen.getByText('Study A')).toBeInTheDocument()
    type('DOI', '10.5555/b')
    expect(screen.queryByText('Study A')).toBeNull()
    fireEvent.click(addButton())
    expect(onSave.mock.calls[0][0]).toMatchObject({ doi: '10.5555/b', title: undefined, authors: undefined })
  })

  it('sends by hand only what the manual form shows, and refuses a year that is not one', () => {
    const onSave = vi.fn()
    render(<Panel onSave={onSave} />)
    type('DOI', '10.5555/typed-in-the-other-mode')
    fireEvent.click(screen.getByRole('button', { name: 'Manual entry' }))
    expect(addButton()).toBeDisabled()
    type('Title', 'Study C')
    type('Authors', 'Roe, J.; Doe, A.')
    type('Year', 'in press')
    fireEvent.click(addButton())
    expect(onSave).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('four digits')
    type('Year', '2021')
    fireEvent.click(addButton())
    expect(onSave).toHaveBeenCalledWith({ ...EMPTY, title: 'Study C', year: '2021', authors: ['Roe, J.', 'Doe, A.'] })
  })
})

it('Copy says whether the citation reached the clipboard', async () => {
  const writeText = vi.fn().mockRejectedValueOnce(new Error('denied')).mockResolvedValue()
  vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } })
  vi.spyOn(console, 'error').mockImplementation(() => {})
  render(<SuggestAltPanel suggestFor={{ candidates: [{ title: 'Study A' }] }} number={3} onClose={() => {}} />)
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Copy' })) })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Could not copy' })) })
  expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument()
  vi.unstubAllGlobals()
})

it('every removed reference can be put back, not only the first six', () => {
  const onRestore = vi.fn()
  const removedRefs = Array.from({ length: 9 }, (_, i) => ({ _stashKey: `k${i}`, title: `Study ${i}` }))
  render(<RemovedRefsStrip removedRefs={removedRefs} onRestore={onRestore} onClear={() => {}} />)
  expect(screen.queryByRole('button', { name: 'Study 8' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Show 3 more' }))
  fireEvent.click(screen.getByRole('button', { name: 'Study 8' }))
  expect(onRestore).toHaveBeenCalledWith(removedRefs[8])
})
