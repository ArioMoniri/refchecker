/*
 * The interface icon set: one 24-unit grid, one stroke width, currentColor.
 * Verdict marks are separate (StatusMark) because they carry meaning; brand
 * logos stay with the screens that need them.
 */
const PATHS = {
  plus: 'M12 5v14M5 12h14',
  minus: 'M5 12h14',
  close: 'M6 6l12 12M18 6L6 18',
  check: 'M5 12.5l4.5 4.5L19 7.5',
  menu: 'M4 7h16M4 12h16M4 17h16',
  more: 'M5 12h.01M12 12h.01M19 12h.01',
  'chevron-down': 'M6 9l6 6 6-6',
  'chevron-up': 'M6 15l6-6 6 6',
  'chevron-right': 'M9 6l6 6-6 6',
  'chevron-left': 'M15 6l-6 6 6 6',
  'arrow-left': 'M19 12H5M11 6l-6 6 6 6',
  'arrow-right': 'M5 12h14M13 6l6 6-6 6',
  'arrow-up': 'M12 19V5M6 11l6-6 6 6',
  external: 'M14 4h6v6M20 4l-9 9M18 14v4a2 2 0 01-2 2H6a2 2 0 01-2-2V8a2 2 0 012-2h4',
  download: 'M12 4v11M7 10.5l5 4.5 5-4.5M4 18v1a1 1 0 001 1h14a1 1 0 001-1v-1',
  upload: 'M12 15V4M7 8.5L12 4l5 4.5M4 18v1a1 1 0 001 1h14a1 1 0 001-1v-1',
  copy: 'M9 9h9a2 2 0 012 2v7a2 2 0 01-2 2h-7a2 2 0 01-2-2V9zM15 9V6a2 2 0 00-2-2H6a2 2 0 00-2 2v7a2 2 0 002 2h3',
  edit: 'M4 20h4L19 9l-4-4L4 16v4zM13 7l4 4',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 12a1 1 0 001 1h8a1 1 0 001-1l1-12M9 7V4h6v3',
  undo: 'M8 5L4 9l4 4M4 9h10a6 6 0 010 12h-3',
  refresh: 'M20 5v5h-5M4 19v-5h5M19 10a7.5 7.5 0 00-13-3M5 14a7.5 7.5 0 0013 3',
  search: 'M11 18a7 7 0 100-14 7 7 0 000 14zM20 20l-4-4',
  'search-plus': 'M11 18a7 7 0 100-14 7 7 0 000 14zM20 20l-4-4M11 8v6M8 11h6',
  settings: 'M4 8h9M17 8h3M15 8a2 2 0 100-.01M4 16h3M11 16h9M9 16a2 2 0 100-.01',
  table: 'M4 5h16v14H4zM4 10h16M4 14.5h16M10 10v9',
  flask: 'M9 4h6M10 4v6l-5 8a1.4 1.4 0 001.2 2h11.6a1.4 1.4 0 001.2-2l-5-8V4M7.6 15h8.8',
  help: 'M12 21a9 9 0 100-18 9 9 0 000 18zM9.4 9.4a2.7 2.7 0 015.3.6c0 1.8-2.7 2.2-2.7 3.7M12 16.8h.01',
  info: 'M12 21a9 9 0 100-18 9 9 0 000 18zM12 11.5V16M12 8h.01',
  alert: 'M12 4L2.8 19.6h18.4L12 4zM12 10v4M12 16.8h.01',
  user: 'M12 12a4 4 0 100-8 4 4 0 000 8zM5 20a7 7 0 0114 0',
  users: 'M9 11.5a3.5 3.5 0 100-7 3.5 3.5 0 000 7zM2.8 19.5a6.2 6.2 0 0112.4 0M16 4.8a3.5 3.5 0 010 6.4M18 14.2a6.2 6.2 0 013.2 5.3',
  chart: 'M4 4v16h16M8 15l3.5-4.5 3 3L20 7',
  chat: 'M5 5h14a1 1 0 011 1v9a1 1 0 01-1 1H9l-5 4V6a1 1 0 011-1z',
  file: 'M7 3h7l5 5v12a1 1 0 01-1 1H7a1 1 0 01-1-1V4a1 1 0 011-1zM14 3v5h5M9 13h6M9 17h6',
  folder: 'M4 6h5l2 2h9v11H4V6z',
  stack: 'M12 4l8 4-8 4-8-4 8-4zM4 12l8 4 8-4M4 16l8 4 8-4',
  library: 'M5 4v16M9 4v16M13 5l5 14.5M5 4h4M5 20h4',
  share: 'M17 8a2.5 2.5 0 100-5 2.5 2.5 0 000 5zM7 14.5a2.5 2.5 0 100-5 2.5 2.5 0 000 5zM17 21a2.5 2.5 0 100-5 2.5 2.5 0 000 5zM9.2 10.8l5.6-3.9M9.2 13.2l5.6 3.9',
  mail: 'M4 6h16v12H4V6zM4 7l8 6 8-6',
  code: 'M9 7l-5 5 5 5M15 7l5 5-5 5',
  clock: 'M12 21a9 9 0 100-18 9 9 0 000 18zM12 7.5V12l3 2',
  book: 'M12 6.5C10 5 7 4.6 4 5v13.5c3-.4 6 0 8 1.5 2-1.5 5-1.9 8-1.5V5c-3-.4-6 0-8 1.5zM12 6.5V20',
  ban: 'M12 21a9 9 0 100-18 9 9 0 000 18zM5.7 5.7l12.6 12.6',
  numbering: 'M9 6h11M9 12h11M9 18h11M4 5l1-.5V8M3.8 15.8h2M3.8 12.4c.4-.6 2-.6 2 .5 0 1-2 1.4-2 2.9M4 18.2h1.8',
  sidebar: 'M5 5h14a1 1 0 011 1v12a1 1 0 01-1 1H5a1 1 0 01-1-1V6a1 1 0 011-1zM9.5 5v14',
  key: 'M8 16a4 4 0 100-8 4 4 0 000 8zM12 12h8M17 12v3',
  sun: 'M12 16a4 4 0 100-8 4 4 0 000 8zM12 3v1.5M12 19.5V21M3 12h1.5M19.5 12H21M5.6 5.6l1.1 1.1M17.3 17.3l1.1 1.1M5.6 18.4l1.1-1.1M17.3 6.7l1.1-1.1',
  moon: 'M20 14.5A8.2 8.2 0 019.5 4 8.2 8.2 0 1020 14.5z',
  logout: 'M10 4H5v16h5M15 8l4 4-4 4M19 12H9',
}

/** Decorative by default; name the control that holds it, not the icon. */
export default function Icon({ name, size = 16, className = '', style, ...props }) {
  const d = PATHS[name]
  if (!d) return null
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.75"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      className={`flex-none ${className}`.trim()}
      style={style}
      {...props}
    >
      <path d={d} />
    </svg>
  )
}

/** The product mark: a checked list on a flat accent tile. */
export function LogoMark({ size = 28 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 100 100" aria-hidden="true" focusable="false" className="flex-none">
      <rect width="100" height="100" rx="24" fill="var(--color-accent)" />
      <path d="M26 32h48M26 51h30M26 70h20" stroke="var(--color-on-accent)" strokeWidth="8" strokeLinecap="round" fill="none" />
      <path d="M57 68l8 8 14-17" stroke="var(--color-on-accent)" strokeWidth="8" strokeLinecap="round" strokeLinejoin="round" fill="none" />
    </svg>
  )
}

export function Spinner({ size = 16, className = '', style }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      aria-hidden="true"
      className={`animate-spin flex-none ${className}`.trim()}
      style={style}
    >
      <circle cx="12" cy="12" r="9" stroke="currentColor" strokeWidth="2.5" opacity="0.25" />
      <path d="M21 12a9 9 0 00-9-9" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" />
    </svg>
  )
}
