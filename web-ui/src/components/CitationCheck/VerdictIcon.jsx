// One shape per state, so a verdict can be read without colour.
const SHAPES = {
  supported: (
    <>
      <circle cx="12" cy="12" r="9.5" />
      <path d="m7.5 12.3 3 3 6-6.6" />
    </>
  ),
  partly_supported: (
    <>
      <circle cx="12" cy="12" r="9.5" />
      <path d="M12 2.5a9.5 9.5 0 0 0 0 19z" fill="currentColor" />
    </>
  ),
  contradicted: (
    <>
      <rect x="2.75" y="2.75" width="18.5" height="18.5" rx="2" />
      <path d="M7 9.5h10M7 14.5h10M14.5 6.5l-5 11" />
    </>
  ),
  inconclusive: (
    <>
      <circle cx="12" cy="12" r="9.5" />
      <path d="M9.3 9.4a2.8 2.8 0 1 1 4 2.6c-.9.4-1.3 1-1.3 1.9" />
      <path d="M12 17h.01" strokeWidth="2.6" />
    </>
  ),
  not_checked: <path d="M5 12h14" strokeWidth="2.6" />,
  waiting: <path d="M5 12h.01M12 12h.01M19 12h.01" strokeWidth="3" />,
}

export default function VerdictIcon({ verdict, size = 18, label }) {
  const shape = SHAPES[verdict] ? verdict : 'waiting'
  return (
    <svg
      width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" data-shape={shape}
      style={{ color: `var(--cc-${shape})`, flex: 'none' }}
      {...(label ? { role: 'img', 'aria-label': label } : { 'aria-hidden': true })}
    >
      {SHAPES[shape]}
    </svg>
  )
}
