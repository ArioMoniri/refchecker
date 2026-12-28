import { isTauri, openExternal } from '../../utils/tauriBridge'
import { useAuthStore } from '../../stores/useAuthStore'
import { useDebugStore } from '../../stores/useDebugStore'
import GlassMenu, { MenuItem, MenuLabel, MenuSeparator } from './GlassMenu'
import Icon from './Icon'
import { GitHubLogo } from './BrandIcons'

// Issues go to the upstream project (Mark Russinovich's repo), not this fork.
const ISSUES_URL = 'https://github.com/markrussinovich/refchecker/issues/new'
const SUPPORT_EMAILS = ['ariorad.moniri@live.acibadem.edu.tr', 'mark.russinovich@microsoft.com']
// Basic, reliable mailto: primary recipient + cc so every client parses it (some
// choke on a bare comma-joined recipient list). Rendered as a real <a href> so
// the OS / global link handler opens the mail client — a JS handler can no-op.
const [SUPPORT_TO, ...SUPPORT_CC] = SUPPORT_EMAILS
const MAILTO_URL = `mailto:${SUPPORT_TO}?cc=${encodeURIComponent(SUPPORT_CC.join(','))}&subject=${encodeURIComponent('RefChecker support')}`

/**
 * Help & support menu in the header: open a GitHub issue, email the
 * maintainers, or show the debug log. External links go through openExternal
 * in the Tauri desktop shell (mailto included).
 */
export default function SupportMenu() {
  const debugVisible = useDebugStore((s) => s.isVisible)
  const toggleDebug = useDebugStore((s) => s.toggleVisible)
  // Same rule as the panel itself: with several users, only admins see the log.
  const canDebug = useAuthStore((s) => !s.multiuser || !!s.user?.is_admin)

  // GitHub issue: desktop hands off to the OS default browser via the shell
  // plugin; in the browser dev build we open a new tab.
  const githubIssue = () => {
    if (isTauri()) { openExternal(ISSUES_URL); return }
    window.open(ISSUES_URL, '_blank', 'noopener,noreferrer')
  }

  // Email: hand the mailto: URL to the OS mail handler. In the desktop shell go
  // through openExternal (the webview itself can't navigate to mailto: — it just
  // renders a blank page); on web, set the CURRENT tab's location to the mailto:
  // URL (a new tab / window.open on a mailto target also renders blank).
  const emailSupport = () => {
    if (isTauri()) { openExternal(MAILTO_URL); return }
    window.location.href = MAILTO_URL
  }

  return (
    <GlassMenu
      label="Help & support"
      width={224}
      trigger={(props) => (
        <button type="button" className="header-iconbtn no-hover-fx" aria-label="Help & support" title="Help & support" {...props}>
          <Icon name="help" size={18} />
        </button>
      )}
    >
      {(close) => (
        <>
          <MenuLabel>Help &amp; support</MenuLabel>
          <MenuItem icon={<GitHubLogo size={16} />} onClick={() => { close(); githubIssue() }}>Open a GitHub issue</MenuItem>
          <MenuItem icon={<Icon name="mail" />} onClick={() => { close(); emailSupport() }}>Email support</MenuItem>
          {canDebug && (
            <>
              <MenuSeparator />
              <MenuItem icon={<Icon name="code" />} onClick={() => { close(); toggleDebug() }}>
                {debugVisible ? 'Hide debug panel' : 'Show debug panel'}
              </MenuItem>
            </>
          )}
        </>
      )}
    </GlassMenu>
  )
}
