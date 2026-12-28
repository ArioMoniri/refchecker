import { useEffect, useRef, useState } from 'react'
import Button from '../common/Button'
import { useCuratorStore } from '../../stores/useCuratorStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import DatasetsView from './DatasetsView'
import FullTextFinder from './FullTextFinder'
import './curator.css'

const TABS = [{ id: 'fulltext', label: 'Full text' }, { id: 'datasets', label: 'Datasets' }]
const WIDE = 1200
const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([hidden]), select:not([disabled]), textarea:not([disabled]), [tabindex="0"]'
const stop = (e) => e.stopPropagation()

function useWide() {
  const [wide, setWide] = useState(() => window.innerWidth >= WIDE)
  useEffect(() => {
    const measure = () => setWide(window.innerWidth >= WIDE)
    window.addEventListener('resize', measure)
    return () => window.removeEventListener('resize', measure)
  }, [])
  return wide
}

function Workspace() {
  const { tab, setTab, close } = useCuratorStore()
  const root = useRef(null)
  const wide = useWide()

  // The app stays mounted underneath, so a running check goes on. It is inert
  // while the workspace is open; Settings opened from here mounts later and is not.
  useEffect(() => {
    const node = root.current
    const others = Array.from(node.parentElement?.children || []).filter((item) => item !== node && !item.inert)
    others.forEach((item) => { item.inert = true })
    node.focus()
    return () => {
      others.forEach((item) => { item.inert = false })
      document.getElementById('curator-open')?.focus()
    }
  }, [])

  // Settings opens on top and does not take the focus itself.
  const settingsOpen = useSettingsStore((s) => s.isSettingsOpen)
  useEffect(() => {
    if (!settingsOpen) return undefined
    const before = document.activeElement
    const frame = requestAnimationFrame(() => {
      const others = Array.from(root.current?.parentElement?.children || []).filter((item) => item !== root.current && !item.inert)
      others.map((item) => item.querySelector(FOCUSABLE)).find(Boolean)?.focus()
    })
    return () => { cancelAnimationFrame(frame); if (before?.isConnected) before.focus() }
  }, [settingsOpen])

  const onKeyDown = (e) => {
    if (e.key !== 'Tab' || useSettingsStore.getState().isSettingsOpen) return
    const scope = root.current.querySelector('[role="dialog"]') || root.current
    const items = Array.from(scope.querySelectorAll(FOCUSABLE)).filter((item) => item.tabIndex >= 0 && item.getClientRects().length)
    if (!items.length) return
    const outside = !scope.contains(document.activeElement)
    if (e.shiftKey && (outside || document.activeElement === items[0] || document.activeElement === scope)) { e.preventDefault(); items.at(-1).focus() }
    else if (!e.shiftKey && (outside || document.activeElement === items.at(-1))) { e.preventDefault(); items[0].focus() }
  }
  const onTabKey = (e) => {
    const index = TABS.findIndex((item) => item.id === tab)
    const next = { ArrowLeft: index - 1, ArrowRight: index + 1, Home: 0, End: TABS.length - 1 }[e.key]
    if (next === undefined) return
    e.preventDefault()
    const target = TABS[(next + TABS.length) % TABS.length]
    setTab(target.id)
    document.getElementById(`curator-tab-${target.id}`)?.focus()
  }

  return (
    // Drag events stop here: a drop in the workspace must not start a reference check.
    <div ref={root} role="dialog" aria-modal="true" aria-label="Full text and datasets" tabIndex={-1} onKeyDown={onKeyDown}
      onDragEnter={stop} onDragLeave={stop} onDragOver={(e) => { e.preventDefault(); stop(e) }} onDrop={(e) => { e.preventDefault(); stop(e) }}
      className="fixed inset-0 flex flex-col focus:outline-none" style={{ zIndex: 45, backgroundColor: 'var(--color-bg-primary)', color: 'var(--color-text-primary)' }}>
      <header className="flex items-center gap-4 px-4 border-b flex-shrink-0" style={{ height: 56, backgroundColor: 'var(--color-bg-secondary)', borderColor: 'var(--color-border)' }}>
        <Button type="button" variant="ghost" size="sm" onClick={close}>
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className="mr-1"><path d="M19 12H5M12 19l-7-7 7-7" /></svg>
          Back to checks
        </Button>
        <div role="tablist" aria-label="Full text and datasets" className="flex gap-1" onKeyDown={onTabKey}>
          {TABS.map((item) => (
            <button key={item.id} type="button" role="tab" id={`curator-tab-${item.id}`} aria-selected={tab === item.id} aria-controls="curator-panel"
              tabIndex={tab === item.id ? 0 : -1} onClick={() => setTab(item.id)} className="px-3 py-1.5 rounded-lg text-sm rc-control"
              style={{ backgroundColor: tab === item.id ? 'var(--color-bg-tertiary)' : 'transparent', fontWeight: tab === item.id ? 600 : 400, color: 'var(--color-text-primary)' }}>
              {item.label}
            </button>
          ))}
        </div>
      </header>
      <main id="curator-panel" role="tabpanel" aria-labelledby={`curator-tab-${tab}`} className="flex-1 min-h-0">
        {tab === 'fulltext' ? <FullTextFinder /> : <DatasetsView wide={wide} />}
      </main>
    </div>
  )
}

/** Full-window workspace: find full text, and build datasets from it. */
export default function CuratorWorkspace() {
  const isOpen = useCuratorStore((s) => s.isOpen)
  return isOpen ? <Workspace /> : null
}
