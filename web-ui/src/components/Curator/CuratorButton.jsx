import { useCuratorStore } from '../../stores/useCuratorStore'

/** Sidebar entry; the workspace returns focus here when it closes. */
export default function CuratorButton({ onOpen }) {
  const open = useCuratorStore((s) => s.open)
  return (
    <button
      type="button"
      id="curator-open"
      onClick={() => { open(); onOpen?.() }}
      className="flex items-center gap-2 w-full px-3 py-2 rounded-md text-sm transition-colors cursor-pointer hover:bg-[var(--color-bg-tertiary)]"
      style={{ color: 'var(--color-text-secondary)' }}
      title="Find open-access full text and extract tables from papers"
    >
      <svg xmlns="http://www.w3.org/2000/svg" className="w-4 h-4" fill="none" viewBox="0 0 24 24" stroke="currentColor" strokeWidth={2} aria-hidden="true">
        <path strokeLinecap="round" strokeLinejoin="round" d="M4 5h16v14H4zM4 10h16M4 14.5h16M10 10v9" />
      </svg>
      <span>Full text &amp; datasets</span>
    </button>
  )
}
