import { useAuthStore } from '../../stores/useAuthStore'
import GlassMenu, { MenuItem, MenuSeparator } from '../common/GlassMenu'
import Icon from '../common/Icon'

/**
 * User avatar + dropdown menu shown in the header when authenticated.
 * Only rendered when auth is enabled.
 */
export default function UserMenu({ onOpenAdmin }) {
  const { user, authRequired, logout } = useAuthStore()

  if (!authRequired || !user) return null

  const initials = (user.name || user.email || '?')
    .split(' ')
    .map((w) => w[0])
    .join('')
    .slice(0, 2)
    .toUpperCase()

  return (
    // 'dialog', not 'menu': it opens with account details, which a menu may not hold.
    <GlassMenu
      role="dialog"
      label="Account"
      width={224}
      trigger={(props) => (
        <button
          type="button"
          className="header-iconbtn header-iconbtn-round no-hover-fx"
          title={user.name || user.email}
          aria-label="User menu"
          {...props}
        >
          {user.avatar_url ? (
            <img src={user.avatar_url} alt="" className="w-7 h-7 rounded-full object-cover" />
          ) : (
            <span
              className="w-7 h-7 rounded-full flex items-center justify-center text-xs font-medium"
              style={{ backgroundColor: 'var(--color-bg-tertiary)', color: 'var(--color-text-primary)' }}
            >
              {initials}
            </span>
          )}
        </button>
      )}
    >
      {(close) => (
        <>
          <div className="px-2 py-1.5">
            {user.name && <p className="text-sm font-medium truncate">{user.name}</p>}
            {user.email && <p className="text-xs truncate" style={{ color: 'var(--color-text-secondary)' }}>{user.email}</p>}
            <p className="text-xs mt-1" style={{ color: 'var(--color-text-secondary)' }}>via {user.provider}</p>
          </div>
          <MenuSeparator />
          {user.is_admin && onOpenAdmin && (
            <MenuItem icon={<Icon name="chart" />} onClick={() => { close(); onOpenAdmin() }}>Admin dashboard</MenuItem>
          )}
          <MenuItem icon={<Icon name="logout" />} onClick={() => { close(false); logout() }}>Sign out</MenuItem>
        </>
      )}
    </GlassMenu>
  )
}
