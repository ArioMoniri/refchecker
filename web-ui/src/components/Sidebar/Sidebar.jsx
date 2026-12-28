import { useEffect, useState, useRef, useCallback } from 'react'
import HistoryList from './HistoryList'
import { useConfigStore } from '../../stores/useConfigStore'
import { useHistoryStore } from '../../stores/useHistoryStore'
import { useCheckStore } from '../../stores/useCheckStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { useAuthStore } from '../../stores/useAuthStore'
import { useResearchStore } from '../../stores/useResearchStore'
import CuratorButton from '../Curator/CuratorButton'
import { useViewStore } from '../../stores/useViewStore'
import { logger } from '../../utils/logger'
import Icon from '../common/Icon'
import { useEscapeLayer, useFocusTrap } from '../common/layers'

const MIN_WIDTH = 220
const MAX_WIDTH = 500
// Narrow windows start narrower, so the content keeps room for the results.
const DEFAULT_WIDTH = typeof window !== 'undefined' && window.innerWidth < 1200 ? 240 : 280
const COLLAPSED_WIDTH = 48
const STORAGE_KEY = 'refchecker-sidebar-width'
const COLLAPSED_KEY = 'refchecker-sidebar-collapsed'

/**
 * Sidebar component containing LLM selector and history list.
 * On mobile (<=1023px) it renders as a slide-out drawer controlled by
 * `mobileOpen` / `onMobileClose` props from App.
 */
export default function Sidebar({ mobileOpen, onMobileClose }) {
  const { fetchConfigs } = useConfigStore()
  const { initializeWithPlaceholder, ensureNewRefcheckItem, selectCheck } = useHistoryStore()
  const status = useCheckStore(s => s.status)
  const reset = useCheckStore(s => s.reset)
  const { toggleSettings } = useSettingsStore()
  const openResearch = useResearchStore(s => s.open)
  const isAuthLoading = useAuthStore(s => s.isLoading)
  const [width, setWidth] = useState(() => {
    const saved = localStorage.getItem(STORAGE_KEY)
    return saved ? Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, parseInt(saved, 10))) : DEFAULT_WIDTH
  })
  const [isResizing, setIsResizing] = useState(false)
  const sidebarRef = useRef(null)
  const drawerRef = useRef(null)
  const setView = useViewStore(s => s.setView)
  useEscapeLayer(!!mobileOpen, () => onMobileClose?.())
  useFocusTrap(drawerRef, !!mobileOpen)
  // Sidebar collapsed state. When true, the sidebar shrinks to a thin
  // rail (just the expand button) so the user gets max horizontal room
  // for the main content. Persisted to localStorage so the choice
  // survives reloads. Desktop-only — mobile keeps the drawer.
  const [collapsed, setCollapsed] = useState(() => {
    try { return localStorage.getItem(COLLAPSED_KEY) === '1' } catch { return false }
  })
  const toggleCollapsed = useCallback(() => {
    setCollapsed(c => {
      const next = !c
      try { localStorage.setItem(COLLAPSED_KEY, next ? '1' : '0') } catch { /* quota */ }
      return next
    })
  }, [])

  useEffect(() => {
    // Don't fetch configs until auth check has finished
    if (isAuthLoading) return
    logger.info('Sidebar', 'Initializing sidebar data')
    fetchConfigs()
    // Use initializeWithPlaceholder for startup - adds placeholder and selects it
    initializeWithPlaceholder()
  }, [fetchConfigs, initializeWithPlaceholder, isAuthLoading])

  // Save width to localStorage when it changes
  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, width.toString())
  }, [width])

  const startResizing = useCallback((e) => {
    e.preventDefault()
    setIsResizing(true)
  }, [])

  const stopResizing = useCallback(() => {
    setIsResizing(false)
  }, [])

  const resize = useCallback((e) => {
    if (isResizing && sidebarRef.current) {
      const newWidth = e.clientX - sidebarRef.current.getBoundingClientRect().left
      if (newWidth >= MIN_WIDTH && newWidth <= MAX_WIDTH) {
        setWidth(newWidth)
      }
    }
  }, [isResizing])

  useEffect(() => {
    if (isResizing) {
      window.addEventListener('mousemove', resize)
      window.addEventListener('mouseup', stopResizing)
      document.body.style.cursor = 'col-resize'
      document.body.style.userSelect = 'none'
    }

    return () => {
      window.removeEventListener('mousemove', resize)
      window.removeEventListener('mouseup', stopResizing)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
    }
  }, [isResizing, resize, stopResizing])

  const startNew = () => {
    ensureNewRefcheckItem()
    if (status !== 'checking') reset()
    setView('check')
    selectCheck(-1)
    onMobileClose?.()
  }

  const onSeparatorKeyDown = (e) => {
    const step = { ArrowLeft: -16, ArrowRight: 16 }[e.key]
    if (!step) return
    e.preventDefault()
    setWidth(w => Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, w + step)))
  }

  const sidebarContent = (
    <>
      <div className="flex-shrink-0 pl-2 pr-12 pt-3 pb-1">
        <button type="button" onClick={startNew} className="rc-nav-item" style={{ color: 'var(--color-accent-text)' }} title="Create new refcheck">
          <Icon name="plus" size={18} />
          <span>New refcheck</span>
        </button>
      </div>

      <nav className="flex-1 flex flex-col overflow-hidden min-h-0" aria-label="History">
        <h2 className="rc-label px-4 pt-3 pb-2">History</h2>
        <HistoryList onOpen={onMobileClose} />
      </nav>

      <div className="flex-shrink-0 px-2 py-2 border-t">
        <button
          type="button"
          onClick={() => {
            openResearch('research')
            onMobileClose?.()
          }}
          className="rc-nav-item"
          title="Research exports and benchmark"
        >
          <Icon name="flask" size={18} />
          <span>Research &amp; Benchmark</span>
        </button>
        <CuratorButton onOpen={onMobileClose} />
        <button
          type="button"
          onClick={() => { toggleSettings(); onMobileClose?.() }}
          className="rc-nav-item"
          title="Settings"
        >
          <Icon name="settings" size={18} />
          <span>Settings</span>
        </button>
      </div>
    </>
  )

  return (
    <>
      <aside
        ref={sidebarRef}
        className="sidebar-desktop flex flex-col h-full relative border-r"
        style={{
          width: collapsed ? COLLAPSED_WIDTH : width,
          minWidth: collapsed ? COLLAPSED_WIDTH : MIN_WIDTH,
          maxWidth: collapsed ? COLLAPSED_WIDTH : MAX_WIDTH,
          backgroundColor: 'var(--sidebar-bg)',
        }}
      >
        <button
          type="button"
          onClick={toggleCollapsed}
          className="sidebar-toggle rc-iconbtn rc-control absolute"
          style={{ top: 15, right: 10 }}
          title={collapsed ? 'Expand sidebar' : 'Hide sidebar'}
          aria-label={collapsed ? 'Expand sidebar' : 'Hide sidebar'}
          aria-expanded={!collapsed}
        >
          <Icon name="sidebar" size={18} />
        </button>

        {/* When collapsed only the toggle and a thin rail remain. */}
        {!collapsed && sidebarContent}

        {!collapsed && (
          <div
            role="separator"
            aria-orientation="vertical"
            aria-label="Sidebar width"
            aria-valuemin={MIN_WIDTH}
            aria-valuemax={MAX_WIDTH}
            aria-valuenow={Math.round(width)}
            tabIndex={0}
            onMouseDown={startResizing}
            onKeyDown={onSeparatorKeyDown}
            className="rc-resizer"
            data-active={isResizing || undefined}
          />
        )}
      </aside>

      <div className="sidebar-backdrop fixed inset-0" data-open={mobileOpen || undefined} onClick={onMobileClose} style={{ zIndex: 'var(--z-drawer)' }} />
      {/* `inert` keeps the off-screen drawer out of the tab order. */}
      <aside
        ref={drawerRef}
        inert={!mobileOpen}
        tabIndex={-1}
        aria-label="Menu"
        className="sidebar-drawer fixed inset-y-0 left-0 flex-col w-72"
        style={{
          backgroundColor: 'var(--sidebar-bg)',
          transform: mobileOpen ? 'translateX(0)' : 'translateX(-100%)',
          zIndex: 'calc(var(--z-drawer) + 1)',
        }}
      >
        {sidebarContent}
      </aside>
    </>
  )
}
