import { isTauri, openExternal } from '../../utils/tauriBridge'

/** A link to a website that also opens from the desktop app. */
export default function OutLink({ href, children }) {
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      onClick={(e) => { if (isTauri()) { e.preventDefault(); openExternal(href) } }}
      style={{ color: 'var(--color-link)', textDecoration: 'underline' }}
    >
      {children}
    </a>
  )
}
