import { useState, useEffect, useCallback, useRef } from 'react'
import { useAuthStore } from '../../stores/useAuthStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { getTeams, createTeam, getTeamMembers, addTeamMember, removeTeamMember, leaveTeam, getTeamActivity, getTeamChecks } from '../../utils/api'
import { logger } from '../../utils/logger'
import GlassMenu, { MenuLabel } from '../common/GlassMenu'
import { errorText } from '../../utils/errorText'
import { useConfirm } from '../common/useConfirm'
import Icon from '../common/Icon'

/**
 * Team switcher / menu in the header (issue #66). Lists the teams the current
 * user owns or belongs to, shows the selected team's members, and lets the
 * owner create a team or add a member by email.
 *
 * Only rendered when auth is enabled (teams require real OAuth users); it
 * opens on the same glass popover as the other header menus.
 */
export default function TeamMenu() {
  const { user, authRequired } = useAuthStore()
  const selectCheck = useHistoryStore((s) => s.selectCheck)
  const [open, setOpen] = useState(false)
  const [teams, setTeams] = useState([])
  const [selectedId, setSelectedId] = useState(null)
  const [members, setMembers] = useState([])
  const [activity, setActivity] = useState([])
  const [teamChecks, setTeamChecks] = useState([])
  const [newTeamName, setNewTeamName] = useState('')
  const [memberEmail, setMemberEmail] = useState('')
  const [confirm, confirmDialog] = useConfirm()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  const loadTeams = useCallback(async () => {
    try {
      const resp = await getTeams()
      const list = resp.data.teams || []
      setTeams(list)
      setSelectedId((prev) => (prev && list.some((t) => t.id === prev) ? prev : (list[0]?.id ?? null)))
    } catch (e) {
      logger.error('TeamMenu', 'Failed to load teams', e)
      setTeams(null)
      setError(`Could not load teams. ${errorText(e)}`)
    }
  }, [])

  // Everything the menu shows about one team. The answer for a team that is no
  // longer selected is dropped.
  const shown = useRef(null)
  const loadTeam = useCallback(async (teamId) => {
    if (shown.current !== teamId) { setMembers([]); setActivity([]); setTeamChecks([]) }
    shown.current = teamId
    if (!teamId) return
    const parts = await Promise.allSettled([getTeamMembers(teamId), getTeamActivity(teamId), getTeamChecks(teamId)])
    if (shown.current !== teamId) return
    const failed = []
    const take = (part, name, label, set) => {
      if (part.status === 'fulfilled') { set(part.value.data[name] || []); return }
      logger.error('TeamMenu', `Failed to load ${label}`, part.reason)
      set(null)
      failed.push(label)
    }
    take(parts[0], 'members', 'members', setMembers)
    take(parts[1], 'activity', 'activity', setActivity)
    take(parts[2], 'checks', 'shared checks', setTeamChecks)
    if (failed.length) setError(`Could not load ${failed.join(', ')}. Close this menu and open it again.`)
  }, [])

  // Load teams when the menu opens.
  useEffect(() => { if (open) { setError(''); loadTeams() } }, [open, loadTeams])
  // Load members + activity + shared checks whenever the selected team changes (while open).
  useEffect(() => {
    if (open) loadTeam(selectedId)
  }, [open, selectedId, loadTeam])

  if (!authRequired || !user) return null

  const selectedTeam = (teams || []).find((t) => t.id === selectedId) || null
  const isOwner = selectedTeam && selectedTeam.owner_user_id === user.id

  const handleCreate = async () => {
    const name = newTeamName.trim()
    if (!name) return
    setBusy(true); setError('')
    try {
      const resp = await createTeam(name)
      setNewTeamName('')
      await loadTeams()
      const created = resp.data.team
      if (created?.id) setSelectedId(created.id)
    } catch (e) {
      setError(`Could not create team. ${errorText(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const handleAddMember = async () => {
    const email = memberEmail.trim()
    if (!email || !selectedId) return
    setBusy(true); setError('')
    try {
      const resp = await addTeamMember(selectedId, { email })
      setMemberEmail('')
      setMembers(resp.data.members || [])
      await loadTeams() // refresh member counts
      await loadTeam(selectedId)
    } catch (e) {
      setError(`Could not add member. ${errorText(e)}`)
    } finally {
      setBusy(false)
    }
  }

  // The menu gives way to the question and comes back with the result.
  const ask = async (question) => {
    setOpen(false)
    const yes = await confirm(question)
    setOpen(true)
    return yes
  }

  const handleRemoveMember = async (member) => {
    const userId = member.user_id
    if (!selectedId || !userId) return
    if (!await ask({
      title: `Remove ${member.name || member.email || 'this member'} from ${selectedTeam.name}?`,
      description: 'They lose access to the checks shared with this team. You can add them again later.',
      actionLabel: 'Remove member', destructive: true,
    })) return
    setBusy(true); setError('')
    try {
      const resp = await removeTeamMember(selectedId, userId)
      setMembers(resp.data.members || [])
      await loadTeams() // refresh member counts
      await loadTeam(selectedId)
    } catch (e) {
      setError(`Could not remove member. ${errorText(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const handleLeave = async () => {
    if (!selectedId) return
    if (!await ask({
      title: `Leave ${selectedTeam.name}?`,
      description: isOwner ? 'You are the only member, so nobody will be left in this team.' : 'You lose access to the checks shared with this team until its owner adds you again.',
      actionLabel: 'Leave team', destructive: true,
    })) return
    setBusy(true); setError('')
    try {
      await leaveTeam(selectedId)
      setSelectedId(null)
      await loadTeams()
    } catch (e) {
      setError(`Could not leave team. ${errorText(e)}`)
    } finally {
      setBusy(false)
    }
  }

  // Render one audit-log entry as a human sentence: who did what to whom.
  const shortName = (email) => (email ? String(email).split('@')[0] : '')
  const activityText = (a) => {
    const actor = shortName(a.actor_email) || 'Someone'
    const target = shortName(a.target_email)
    switch (a.action) {
      case 'created_team': return `${actor} created the team`
      case 'added_member': return `${actor} added ${target || 'a member'}${a.detail && a.detail !== 'member' ? ` as ${a.detail}` : ''}`
      case 'removed_member': return `${actor} removed ${target || 'a member'}`
      case 'left_team': return `${actor} left the team`
      default: return `${actor} · ${a.action}`
    }
  }
  const fmtWhen = (s) => {
    if (!s) return ''
    // SQLite CURRENT_TIMESTAMP is UTC without a zone — append Z so it parses as UTC.
    const d = new Date(String(s).replace(' ', 'T') + 'Z')
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
  }

  return (
    <>
    {confirmDialog}
    <GlassMenu
      role="dialog"
      label="Teams"
      width={288}
      open={open}
      onOpenChange={setOpen}
      trigger={(props) => (
        <button type="button" className="header-iconbtn no-hover-fx" aria-label="Teams" title="Teams" {...props}>
          <Icon name="users" size={18} />
        </button>
      )}
    >
          <MenuLabel>Teams</MenuLabel>

          {/* Team switcher */}
          {teams?.length > 0 ? (
            <div className="px-2 pb-2">
              <select
                value={selectedId ?? ''}
                onChange={(e) => setSelectedId(Number(e.target.value))}
                className="rc-select" aria-label="Team"
              >
                {teams.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name} ({t.member_count})
                  </option>
                ))}
              </select>
            </div>
          ) : teams && (
            <p className="px-2 pb-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
              You are not in any team yet.
            </p>
          )}

          {/* Members of the selected team */}
          {selectedTeam && (
            <div className="px-2 pb-2 border-t" style={{ borderColor: 'var(--color-border)' }}>
              <p className="text-xs font-medium mt-2 mb-1" style={{ color: 'var(--color-text-secondary)' }}>
                Members
              </p>
              <ul className="max-h-40 overflow-y-auto space-y-1">
                {(members || []).map((m) => (
                  <li key={m.user_id} className="flex items-center justify-between text-sm gap-2" style={{ color: 'var(--color-text-primary)' }}>
                    <span className="truncate flex-1 min-w-0">{m.name || m.email || `User ${m.user_id}`}</span>
                    <span className="text-xs flex-none" style={{ color: 'var(--color-text-secondary)' }}>{m.role}</span>
                    {/* Owner can remove anyone except the owner. */}
                    {isOwner && m.user_id !== selectedTeam.owner_user_id && (
                      <button
                        type="button"
                        onClick={() => handleRemoveMember(m)}
                        disabled={busy}
                        className="text-xs flex-none disabled:opacity-50 hover:opacity-80"
                        style={{ color: 'var(--color-error)' }}
                        aria-label={`Remove ${m.name || m.email || `user ${m.user_id}`}`}
                        title="Remove member"
                      >
                        Remove
                      </button>
                    )}
                  </li>
                ))}
              </ul>

              {/* Leave the team (hidden for an owner who still has other members). */}
              {members && !(isOwner && members.length > 1) && (
                <button
                  type="button"
                  onClick={handleLeave}
                  disabled={busy}
                  className="text-xs mt-2 disabled:opacity-50 hover:opacity-80"
                  style={{ color: 'var(--color-error)' }}
                  title="Leave this team"
                >
                  Leave team
                </button>
              )}

              {/* Owner-only: add a member by email */}
              {isOwner && (
                <div className="flex gap-1 mt-2">
                  <input
                    type="email"
                    value={memberEmail}
                    onChange={(e) => setMemberEmail(e.target.value)}
                    onKeyDown={(e) => { if (e.key === 'Enter') handleAddMember() }}
                    placeholder="Member email" aria-label="Member email"
                    className="rc-input flex-1 min-w-0"
                  />
                  <button
                    type="button"
                    onClick={handleAddMember}
                    disabled={busy || !memberEmail.trim()}
                    className="rc-btn rc-btn-form rc-btn-primary rc-control flex-none"
                  >
                    Add
                  </button>
                </div>
              )}

              {/* Activity log — who created the team, added/removed which member, who left. */}
              <div className="mt-2 pt-2 border-t" style={{ borderColor: 'var(--color-border)' }}>
                <p className="text-xs font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>Activity</p>
                {!activity ? null : activity.length === 0 ? (
                  <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>No activity yet.</p>
                ) : (
                  <ul className="max-h-40 overflow-y-auto space-y-1">
                    {activity.map((a) => (
                      <li key={a.id} className="text-xs flex items-baseline justify-between gap-2">
                        <span className="truncate min-w-0" style={{ color: 'var(--color-text-secondary)' }}>{activityText(a)}</span>
                        <span className="flex-none whitespace-nowrap" style={{ color: 'var(--color-text-secondary)' }}>{fmtWhen(a.created_at)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              {/* Shared checks — checks any member shared with this team (R26). */}
              <div className="mt-2 pt-2 border-t" style={{ borderColor: 'var(--color-border)' }}>
                <p className="text-xs font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>Shared checks</p>
                {!teamChecks ? null : teamChecks.length === 0 ? (
                  <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>No checks shared with this team yet.</p>
                ) : (
                  <ul className="max-h-40 overflow-y-auto space-y-1">
                    {teamChecks.map((c) => (
                      <li key={c.id}>
                        <button
                          type="button"
                          onClick={() => { setOpen(false); selectCheck?.(c.id) }}
                          className="w-full text-left text-xs truncate hover:opacity-80"
                          style={{ color: 'var(--color-text-primary)' }}
                          title={c.paper_title || c.paper_source || `Check #${c.id}`}
                        >
                          {c.paper_title || c.paper_source || `Check #${c.id}`}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}

          {/* Create a new team */}
          <div className="px-2 py-2 border-t" style={{ borderColor: 'var(--color-border)' }}>
            <p className="text-xs font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>
              Create a team
            </p>
            <div className="flex gap-1">
              <input
                type="text"
                value={newTeamName}
                onChange={(e) => setNewTeamName(e.target.value)}
                onKeyDown={(e) => { if (e.key === 'Enter') handleCreate() }}
                placeholder="Team name" aria-label="Team name"
                className="rc-input flex-1 min-w-0"
              />
              <button
                type="button"
                onClick={handleCreate}
                disabled={busy || !newTeamName.trim()}
                className="rc-btn rc-btn-form rc-btn-primary rc-control flex-none"
              >
                Create
              </button>
            </div>
          </div>

          {error && (
            <p role="alert" className="px-2 pb-2 text-xs" style={{ color: 'var(--color-error)' }}>{error}</p>
          )}
    </GlassMenu>
    </>
  )
}
