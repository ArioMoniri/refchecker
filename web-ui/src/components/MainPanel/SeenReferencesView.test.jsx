import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({ listSeenReferences: vi.fn(), clearSeenReferences: vi.fn(), backfillSeenReferences: vi.fn() }))
vi.mock('../../utils/api', async () => ({ ...await vi.importActual('../../utils/api'), ...api }))

import SeenReferencesView from './SeenReferencesView'

const answer = (count, extra = {}) => ({ data: {
  total: 250, matching: count, can_manage: true,
  items: Array.from({ length: Math.min(100, count) }, (_, i) => ({ identity_key: `k${i}`, title: `Study ${i}`, status: 'verified', times_seen: 1 })), ...extra,
} })

beforeEach(() => { Object.values(api).forEach((f) => f.mockReset()) })

it('pages count what the search matches, not the whole list', async () => {
  api.listSeenReferences.mockImplementation((_limit, _offset, q) => Promise.resolve(answer(q ? 3 : 250)))
  render(<SeenReferencesView />)
  expect(await screen.findByText('1–100 of 250')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Next' }))
  expect(await screen.findByText('101–200 of 250')).toBeInTheDocument()
  fireEvent.change(screen.getByRole('textbox', { name: 'Search seen references' }), { target: { value: 'roe' } })
  expect(await screen.findByText(/3 match the search/)).toBeInTheDocument()
  expect(api.listSeenReferences).toHaveBeenLastCalledWith(100, 0, 'roe')
  expect(screen.queryByRole('button', { name: 'Next' })).toBeNull()
})

it('shows the answer to the last search, whatever order the answers arrive in', async () => {
  const waiting = {}
  api.listSeenReferences.mockImplementation((_l, _o, q) => new Promise((resolve) => { waiting[q] = resolve }))
  render(<SeenReferencesView />)
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'new' } })
  await waitFor(() => expect(waiting.new).toBeTruthy())
  await act(async () => { waiting.new(answer(1)) })
  await act(async () => { waiting[''](answer(250)) })
  expect(screen.getAllByText(/^Study/)).toHaveLength(1)
})

it('does not call the list empty when it could not be loaded', async () => {
  api.listSeenReferences.mockRejectedValueOnce({ isAxiosError: true }).mockResolvedValue(answer(1))
  render(<SeenReferencesView />)
  expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded')
  expect(screen.queryByText('No references seen yet')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
  expect(await screen.findByText('Study 0')).toBeInTheDocument()
})

it('offers no way to empty a shared list to someone who may not', async () => {
  api.listSeenReferences.mockResolvedValue(answer(1, { shared: true, can_manage: false }))
  render(<SeenReferencesView />)
  expect(await screen.findByText(/Only an administrator can clear it/)).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: 'Clear list' })).toBeNull()
})
