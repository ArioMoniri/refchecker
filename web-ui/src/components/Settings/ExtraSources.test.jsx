import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ExtraSources from './ExtraSources'
import { useSettingsStore } from '../../stores/useSettingsStore'

const setting = {
  value: '', label: 'Additional sources', description: 'Searched in addition to the standard sources. Off by default.',
  options: [
    { name: 'europe_pmc', label: 'Europe PMC', hint: 'Life-science articles, preprints and some books.' },
    { name: 'open_library', label: 'Open Library', hint: 'Books.' },
  ],
}

describe('ExtraSources', () => {
  beforeEach(() => useSettingsStore.setState({ settings: { extra_sources: setting }, error: null }))
  afterEach(() => vi.restoreAllMocks())

  it('lists what the server offers, all off', () => {
    render(<ExtraSources />)
    expect(screen.getByRole('group', { name: 'Additional sources' })).toBeInTheDocument()
    const boxes = screen.getAllByRole('checkbox')
    expect(boxes).toHaveLength(2)
    boxes.forEach(box => expect(box).not.toBeChecked())
  })

  it('saves the ticked names', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_url, init) => (
      new Response(JSON.stringify({ value: JSON.parse(init.body).value }))
    ))
    render(<ExtraSources />)
    fireEvent.click(screen.getByLabelText(/Open Library/))
    await waitFor(() => expect(screen.getByLabelText(/Open Library/)).toBeChecked())
    expect(fetchMock.mock.calls[0][0]).toContain('/api/settings/extra_sources')
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ value: 'open_library' })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('returns to the saved value when saving fails', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('', { status: 500 }))
    render(<ExtraSources />)
    fireEvent.click(screen.getByLabelText(/Europe PMC/))
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not save. Try again.')
    expect(screen.getByLabelText(/Europe PMC/)).not.toBeChecked()
  })

  it('stays usable while saving and sends quick changes in order', async () => {
    const replies = []
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation((_url, init) => new Promise(resolve => {
      replies.push(() => resolve(new Response(JSON.stringify({ value: JSON.parse(init.body).value }))))
    }))
    render(<ExtraSources />)
    const europe = screen.getByLabelText(/Europe PMC/)
    const library = screen.getByLabelText(/Open Library/)
    europe.focus()
    fireEvent.click(europe)
    expect(europe).toBeEnabled()
    expect(europe).toHaveFocus()
    fireEvent.click(library)
    expect(fetchMock).toHaveBeenCalledTimes(1)
    replies[0]()
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2))
    expect(europe).toBeChecked()
    expect(library).toBeChecked()
    replies[1]()
    await waitFor(() => expect(useSettingsStore.getState().settings.extra_sources.value).toBe('europe_pmc,open_library'))
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toEqual({ value: 'europe_pmc,open_library' })
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('says when the list could not be loaded', () => {
    useSettingsStore.setState({ settings: {}, error: 'offline' })
    render(<ExtraSources />)
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load the source list. Close Settings and open it again.')
  })
})
