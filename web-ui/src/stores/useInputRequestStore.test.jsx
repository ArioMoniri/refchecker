import { act, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ startCheck: vi.fn(() => new Promise(() => {})) }))
vi.mock('../utils/api', async () => {
  const actual = await vi.importActual('../utils/api')
  const quiet = Object.fromEntries(Object.entries(actual).map(([k, v]) => [k, typeof v === 'function' ? vi.fn(() => Promise.resolve({ data: {} })) : v]))
  return { ...quiet, ...api }
})
import InputSection from '../components/MainPanel/InputSection'
import { openFiles, openPaper, useInputRequestStore } from './useInputRequestStore'
import { useHistoryStore } from './useHistoryStore'
import { useViewStore } from './useViewStore'

beforeEach(() => {
  api.startCheck.mockClear()
  useInputRequestStore.setState({ request: null })
  useHistoryStore.setState({ history: [], selectedCheckId: 4, selectedCheck: { id: 4 } })
  useViewStore.setState({ view: 'seen' })
})

it('opens the form from any view, and starts one dropped paper', async () => {
  openFiles([new File(['x'], 'paper.pdf')])
  expect(useViewStore.getState().view).toBe('check')
  expect(useHistoryStore.getState().selectedCheckId).toBe(-1)
  // The form was not on screen when the file was dropped.
  render(<InputSection />)
  await waitFor(() => expect(api.startCheck).toHaveBeenCalledTimes(1))
  expect(api.startCheck.mock.calls[0][0].get('file').name).toBe('paper.pdf')
})

it('lists several dropped papers instead of checking only the first', async () => {
  render(<InputSection />)
  act(() => openFiles([new File(['x'], 'one.pdf'), new File(['y'], 'two.bib')]))
  expect(await screen.findByText('one.pdf')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Check 2 files' })).toBeEnabled()
  expect(api.startCheck).not.toHaveBeenCalled()
})

it('starts a paper given by its address', async () => {
  openPaper('https://example.org/paper')
  render(<InputSection />)
  await waitFor(() => expect(api.startCheck).toHaveBeenCalledTimes(1))
  expect(api.startCheck.mock.calls[0][0].get('source_value')).toBe('https://example.org/paper')
})
