import { useState, useEffect, useCallback } from 'react'
import Sidebar from './components/Sidebar/Sidebar'
import MainPanel from './components/MainPanel/MainPanel'
import DebugPanel from './components/DebugPanel'
import LiveWebSocketManager from './components/LiveWebSocketManager'
import LoginPage from './components/Auth/LoginPage'
import UserMenu from './components/Auth/UserMenu'
import TeamMenu from './components/Auth/TeamMenu'
import SupportMenu from './components/common/SupportMenu'
import UpdateBanner from './components/common/UpdateBanner'
import GlassBar from './components/common/GlassBar'
import SegmentedControl from './components/common/SegmentedControl'
import Icon, { LogoMark, Spinner } from './components/common/Icon'
import { GitHubLogo } from './components/common/BrandIcons'
import lazyPanel from './components/common/lazyPanel'
import { useCuratorStore } from './stores/useCuratorStore'
import { applyGlassMode, applyTheme, THEME_KEY } from './utils/appearance'
import { useViewStore } from './stores/useViewStore'
import { useResearchStore } from './stores/useResearchStore'
import { useHistoryStore } from './stores/useHistoryStore'
import { logger } from './utils/logger'
import { useAuthStore } from './stores/useAuthStore'
import { useSettingsStore } from './stores/useSettingsStore'
import { isTauri, openExternal } from './utils/tauriBridge'
import { useStyleStore } from './stores/useStyleStore'

const UPSTREAM_GITHUB_URL = 'https://github.com/markrussinovich/refchecker'

const SettingsPanel = lazyPanel(() => import('./components/Settings/SettingsPanel'), { overlay: true })
const AdminPanel = lazyPanel(() => import('./components/Admin/AdminPanel'), { overlay: true })
const CuratorWorkspace = lazyPanel(() => import('./components/Curator/CuratorWorkspace'), { overlay: true })
const ResearchPanel = lazyPanel(() => import('./components/Research/ResearchPanel'), { overlay: true })

function App() {
  const [theme, setTheme] = useState(() => {
    const saved = localStorage.getItem(THEME_KEY)
    return saved || 'system'
  })

  // Auth state
  const { user, authRequired, isLoading: authLoading, init: initAuth } = useAuthStore()
  const loadStylePreferences = useStyleStore(s => s.loadPreferences)
  // Lets the header open Settings straight to the Accounts & Teams pane — the
  // canonical entry point for sign-in/teams, reachable even in single-user mode.
  const openSettings = useSettingsStore(s => s.openSettings)
  // Admin dashboard visibility. Kept in App rather than a store because the
  // user menu is the only thing that opens it.
  const [adminOpen, setAdminOpen] = useState(false)

  // Initialise auth once on mount
  useEffect(() => {
    initAuth()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (authLoading) return
    if (authRequired && !user) return
    loadStylePreferences({ seedFromLocal: !authRequired })
  }, [authLoading, authRequired, user, loadStylePreferences])

  useEffect(() => {
    logger.debug('App', `Theme changed to: ${theme}`)
    applyTheme(theme)
    localStorage.setItem(THEME_KEY, theme)
  }, [theme])

  // Listen for system theme changes when in 'system' mode
  useEffect(() => {
    const mediaQuery = window.matchMedia('(prefers-color-scheme: dark)')
    const handleChange = () => {
      if (theme === 'system') applyTheme('system')
    }
    mediaQuery.addEventListener('change', handleChange)
    return () => mediaQuery.removeEventListener('change', handleChange)
  }, [theme])

  // Follow the system's transparency and contrast settings as they change.
  useEffect(() => {
    applyGlassMode()
    const queries = ['(prefers-reduced-transparency: reduce)', '(prefers-contrast: more)'].map((q) => window.matchMedia(q))
    queries.forEach((q) => q.addEventListener('change', applyGlassMode))
    return () => queries.forEach((q) => q.removeEventListener('change', applyGlassMode))
  }, [])

  const view = useViewStore(s => s.view)
  const setView = useViewStore(s => s.setView)
  const settingsUsed = useOnce(useSettingsStore(s => s.isSettingsOpen))
  const researchUsed = useOnce(useResearchStore(s => s.isOpen))
  const adminUsed = useOnce(adminOpen)
  const curatorUsed = useOnce(useCuratorStore(s => s.isOpen))

  // Mobile sidebar drawer state
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const closeSidebar = useCallback(() => setSidebarOpen(false), [])

  // Auto-close mobile sidebar when a history item is selected
  const selectedCheckId = useHistoryStore(state => state.selectedCheckId)
  useEffect(() => {
    setSidebarOpen(false)
  }, [selectedCheckId])

  // Global Cmd+Opt+I / Ctrl+Shift+I shortcut to open DevTools in
  // signed/release Tauri builds. WebKit's default DevTools shortcut
  // is blocked on signed macOS apps, leaving users unable to inspect
  // the console — which broke our ability to diagnose drag-drop
  // failures over the v0.7.32–v0.7.39 cycle. The custom Tauri command
  // `open_devtools` (registered in main.rs, compiled in via the
  // `devtools` cargo feature in v0.7.40) routes around the limitation.
  useEffect(() => {
    if (!window.__TAURI_INTERNALS__?.invoke) return
    const onKey = (e) => {
      const mac = (e.metaKey && e.altKey && (e.key === 'i' || e.key === 'I'))
      const win = (e.ctrlKey && e.shiftKey && (e.key === 'I' || e.key === 'i'))
      if (mac || win) {
        e.preventDefault()
        window.__TAURI_INTERNALS__.invoke('open_devtools').catch((err) => {
          console.warn('open_devtools failed', err)
        })
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // Only show auth loading spinner if we already know auth is required
  // (avoids blocking the entire UI while checking providers in single-user mode)
  if (authLoading && authRequired) {
    return (
      <div
        className="flex h-screen items-center justify-center"
        style={{ backgroundColor: 'var(--color-bg-primary)' }}
      >
        <span role="status" aria-label="Loading" style={{ color: 'var(--color-text-muted)' }}><Spinner size={24} /></span>
      </div>
    )
  }

  // When auth is required and no user is logged in, show the login page
  if (authRequired && !user) {
    return <LoginPage />
  }

  const openAdmin = () => setAdminOpen(true)

  return (
    <div className="flex h-screen" style={{ backgroundColor: 'var(--color-bg-primary)' }}>
      <a href="#main" className="rc-skip-link">Skip to main content</a>
      <Sidebar mobileOpen={sidebarOpen} onMobileClose={closeSidebar} />

      {/* The top bar is laid over the scroller, so the page slides beneath the glass. */}
      <div className="flex-1 min-w-0 flex flex-col overflow-hidden relative">
        <LiveWebSocketManager />
        <GlassBar as="header" position="top" className="px-3 lg:px-6">
          <div className="rc-topbar-side gap-2">
            <button
              type="button"
              onClick={() => setSidebarOpen(true)}
              className="header-iconbtn no-hover-fx rc-menu-button"
              aria-label="Open menu"
              title="Open menu"
            >
              <Icon name="menu" size={18} />
            </button>
            <LogoMark size={26} />
            <h1 className="rc-wordmark header-title-text">RefChecker</h1>
          </div>
          <SegmentedControl
            aria-label="View"
            size="sm"
            className="ml-2 lg:ml-4"
            value={view}
            onValueChange={setView}
            items={[
              { value: 'check', label: 'Current check' },
              { value: 'seen', label: 'Seen references', title: 'Every reference RefChecker has ever verified, across all checks' },
            ]}
          />
          <div className="rc-topbar-side ml-auto">
            <a
              href={UPSTREAM_GITHUB_URL}
              target="_blank"
              rel="noopener noreferrer"
              onClick={(e) => {
                if (!isTauri()) return
                if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return
                e.preventDefault()
                openExternal(UPSTREAM_GITHUB_URL)
              }}
              className="header-github-link header-iconbtn no-hover-fx"
              aria-label="View RefChecker on GitHub"
              title="View RefChecker on GitHub"
            >
              <GitHubLogo size={18} />
            </a>
            <SupportMenu />
            {/* Teams switcher/menu (only visible when auth is enabled + signed in) */}
            <TeamMenu />
            {/* Accounts & Teams entry point — always reachable. When auth is
                enabled but signed out, it's an explicit "Sign in" button; in
                single-user desktop mode it opens the pane explaining how to
                enable accounts + teams. Hidden once a user is signed in
                (UserMenu takes over below). */}
            {!(authRequired && user) && (
              <button
                type="button"
                onClick={() => openSettings('Accounts')}
                onPointerEnter={SettingsPanel.preload}
                className="header-iconbtn no-hover-fx gap-1.5"
                aria-label={authRequired ? 'Sign in' : 'Accounts and teams'}
                title={authRequired ? 'Sign in' : 'Accounts & Teams'}
              >
                <Icon name="user" size={18} />
                {authRequired && <span className="hidden sm:inline text-sm font-medium">Sign in</span>}
              </button>
            )}
            {/* Admin dashboard. In hosted mode this lives in the user menu; in
                single-user mode there is no user menu, and the local operator
                already has unrestricted access to the same database, so expose
                it directly. */}
            {!authRequired && (
              <button
                type="button"
                onClick={openAdmin}
                className="header-iconbtn no-hover-fx"
                aria-label="Admin dashboard"
                title="Admin dashboard"
              >
                <Icon name="chart" size={18} />
              </button>
            )}
            {/* User menu (only visible when auth is enabled + signed in) */}
            <UserMenu onOpenAdmin={openAdmin} />
          </div>
        </GlassBar>

        {/* New-release banner (desktop: Tauri updater; web: /api/update). It sits
            in the scroller, so it pushes the page down instead of covering it. */}
        <MainPanel banner={<UpdateBanner />} />
      </div>

      <DebugPanel />

      {/* Heavy panels load on first use and stay mounted afterwards. */}
      {settingsUsed && <SettingsPanel theme={theme} onThemeChange={setTheme} />}
      {adminUsed && <AdminPanel open={adminOpen} onClose={() => setAdminOpen(false)} />}
      {researchUsed && <ResearchPanel />}

      {/* Full-text finder + dataset curator (opened from the sidebar) */}
      {curatorUsed && <CuratorWorkspace />}
    </div>
  )
}

/** True from the first time `flag` is true. */
function useOnce(flag) {
  const [used, setUsed] = useState(flag)
  if (flag && !used) setUsed(true)
  return used
}

export default App
