import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'

const api = vi.hoisted(() => ({
  getTeams: vi.fn(), getTeamMembers: vi.fn(), getTeamActivity: vi.fn(), getTeamChecks: vi.fn(), removeTeamMember: vi.fn(),
}))
vi.mock('../../utils/api', async () => ({ ...await vi.importActual('../../utils/api'), ...api }))

import { useAuthStore } from '../../stores/useAuthStore'
import TeamMenu from './TeamMenu'

beforeEach(() => {
  Object.values(api).forEach((f) => f.mockReset())
  useAuthStore.setState({ authRequired: true, user: { id: 1, name: 'A Roe' } })
  api.getTeams.mockResolvedValue({ data: { teams: [{ id: 7, name: 'Readers', member_count: 2, owner_user_id: 1 }] } })
  api.getTeamMembers.mockResolvedValue({ data: { members: [{ user_id: 1, name: 'A Roe', role: 'owner' }, { user_id: 2, name: 'B Doe', role: 'member' }] } })
  api.getTeamActivity.mockResolvedValue({ data: { activity: [] } })
  api.getTeamChecks.mockResolvedValue({ data: { checks: [] } })
  api.removeTeamMember.mockResolvedValue({ data: { members: [] } })
})

const openMenu = () => { render(<TeamMenu />); fireEvent.click(screen.getByRole('button', { name: 'Teams' })) }

it('asks before it removes a member', async () => {
  openMenu()
  fireEvent.click(await screen.findByRole('button', { name: 'Remove B Doe' }))
  expect(await screen.findByText('Remove B Doe from Readers?')).toBeInTheDocument()
  expect(api.removeTeamMember).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Remove member' }))
  await waitFor(() => expect(api.removeTeamMember).toHaveBeenCalledWith(7, 2))
})

it('does not call a list empty when it could not be loaded', async () => {
  api.getTeamActivity.mockRejectedValue(new Error('x'))
  openMenu()
  expect(await screen.findByRole('alert')).toHaveTextContent('Could not load activity')
  expect(screen.queryByText('No activity yet.')).toBeNull()
  expect(screen.getByText('No checks shared with this team yet.')).toBeInTheDocument()
})
