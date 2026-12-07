import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  tauri: false,
  getUpdateInfo: vi.fn(),
  invokeTauri: vi.fn(),
  getAppVersion: vi.fn(async () => '0.9.22'),
  openExternal: vi.fn(),
  channels: [],
}))

vi.mock('../../utils/api', () => ({
  getUpdateInfo: mocks.getUpdateInfo,
}))

vi.mock('../../utils/tauriBridge', () => ({
  isTauri: () => mocks.tauri,
  invokeTauri: mocks.invokeTauri,
  getAppVersion: mocks.getAppVersion,
  openExternal: mocks.openExternal,
}))

vi.mock('@tauri-apps/api/core', () => ({
  Channel: class {
    constructor() { this.onmessage = null; mocks.channels.push(this) }
  },
}))

import UpdateBanner from './UpdateBanner'

const DISMISS_KEY = 'refchecker.updateBanner.dismissedVersion'

function serverPayload(overrides = {}) {
  return {
    data: {
      current: '3.1.18',
      latest: '3.1.20',
      update_available: true,
      published_at: '2026-12-01T10:00:00Z',
      notes_markdown: '## Highlights\n- **Update banner** in the app\n- [Docs](https://example.org/docs)',
      url: 'https://github.com/markrussinovich/refchecker/releases/tag/v3.1.20',
      channel: 'python',
      install_method: 'pip',
      upgrade_commands: ['pip install -U academic-refchecker'],
      ...overrides,
    },
  }
}

describe('UpdateBanner (web / server mode)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.tauri = false
    mocks.channels = []
    window.localStorage.getItem.mockReturnValue(null)
  })

  it('shows version, current version, release date and upgrade command', async () => {
    mocks.getUpdateInfo.mockResolvedValue(serverPayload())
    render(<UpdateBanner />)
    expect(await screen.findByText('RefChecker v3.1.20 is available')).toBeInTheDocument()
    expect(screen.getByText(/you have v3\.1\.18/)).toBeInTheDocument()
    expect(screen.getByText(/released 2026-12-01/)).toBeInTheDocument()
    expect(screen.getByText('pip install -U academic-refchecker')).toBeInTheDocument()
    // No desktop installer button in server mode.
    expect(screen.queryByText('Update and restart')).toBeNull()
  })

  it('renders nothing when no update is available or the request fails', async () => {
    mocks.getUpdateInfo.mockResolvedValue(serverPayload({ update_available: false }))
    const { container, unmount } = render(<UpdateBanner />)
    await waitFor(() => expect(mocks.getUpdateInfo).toHaveBeenCalled())
    expect(container.innerHTML).toBe('')
    unmount()

    mocks.getUpdateInfo.mockRejectedValue(new Error('offline'))
    const r2 = render(<UpdateBanner />)
    await waitFor(() => expect(mocks.getUpdateInfo).toHaveBeenCalledTimes(2))
    expect(r2.container.innerHTML).toBe('')
  })

  it('collapsible "What\'s new" renders the markdown notes', async () => {
    mocks.getUpdateInfo.mockResolvedValue(serverPayload())
    render(<UpdateBanner />)
    const toggle = await screen.findByText("What's new")
    expect(screen.queryByTestId('update-notes')).toBeNull()
    fireEvent.click(toggle)
    const notes = screen.getByTestId('update-notes')
    expect(notes.querySelector('strong')?.textContent).toBe('Update banner')
    expect(notes.querySelector('a')?.getAttribute('href')).toBe('https://example.org/docs')
    fireEvent.click(screen.getByText("Hide what's new"))
    expect(screen.queryByTestId('update-notes')).toBeNull()
  })

  it('never renders HTML from the release notes', async () => {
    const evil = 'Hello <script>window.__pwned = 1</script>\n\n<img src=x onerror="window.__pwned = 2">\n\n[click](javascript:alert(1))'
    mocks.getUpdateInfo.mockResolvedValue(serverPayload({ notes_markdown: evil }))
    render(<UpdateBanner />)
    fireEvent.click(await screen.findByText("What's new"))
    const notes = screen.getByTestId('update-notes')
    expect(notes.querySelector('script')).toBeNull()
    expect(notes.querySelector('img')).toBeNull()
    expect(notes.querySelector('a')).toBeNull() // javascript: link stays text
    // The markup is visible as inert text instead.
    expect(notes.textContent).toContain('<script>')
    expect(notes.textContent).toContain('onerror')
    expect(window.__pwned).toBeUndefined()
  })

  it('View release opens the release url', async () => {
    mocks.getUpdateInfo.mockResolvedValue(serverPayload())
    render(<UpdateBanner />)
    fireEvent.click(await screen.findByText('View release'))
    expect(mocks.openExternal).toHaveBeenCalledWith('https://github.com/markrussinovich/refchecker/releases/tag/v3.1.20')
  })

  it('Dismiss hides the banner and persists the dismissed version', async () => {
    mocks.getUpdateInfo.mockResolvedValue(serverPayload())
    render(<UpdateBanner />)
    fireEvent.click(await screen.findByText('Dismiss'))
    expect(window.localStorage.setItem).toHaveBeenCalledWith(DISMISS_KEY, '3.1.20')
    expect(screen.queryByTestId('update-banner')).toBeNull()
  })

  it('stays hidden for a dismissed version but reappears for a newer one', async () => {
    window.localStorage.getItem.mockImplementation((k) => (k === DISMISS_KEY ? '3.1.20' : null))
    mocks.getUpdateInfo.mockResolvedValue(serverPayload())
    const { container, unmount } = render(<UpdateBanner />)
    await waitFor(() => expect(mocks.getUpdateInfo).toHaveBeenCalled())
    expect(container.innerHTML).toBe('')
    unmount()

    mocks.getUpdateInfo.mockResolvedValue(serverPayload({ latest: '3.1.21' }))
    render(<UpdateBanner />)
    expect(await screen.findByText('RefChecker v3.1.21 is available')).toBeInTheDocument()
  })

  it('shows both pip and docker instructions when the deployment is unknown', async () => {
    mocks.getUpdateInfo.mockResolvedValue(serverPayload({
      install_method: 'unknown',
      upgrade_commands: ['pip install -U academic-refchecker', 'docker pull ghcr.io/markrussinovich/refchecker:latest'],
    }))
    render(<UpdateBanner />)
    expect(await screen.findByText('docker pull ghcr.io/markrussinovich/refchecker:latest')).toBeInTheDocument()
    expect(screen.getByText('pip install -U academic-refchecker')).toBeInTheDocument()
  })
})

describe('UpdateBanner (desktop / Tauri mode)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocks.tauri = true
    mocks.channels = []
    window.localStorage.getItem.mockReturnValue(null)
  })

  it('uses the Tauri updater check result, not the backend', async () => {
    mocks.invokeTauri.mockImplementation(async (cmd) => {
      if (cmd === 'plugin:updater|check') {
        return { rid: 7, currentVersion: '0.9.22', version: '0.9.23', date: '2026-12-02 10:00:00.0 +00:00:00', body: '- Desktop **notes**' }
      }
      return null
    })
    render(<UpdateBanner />)
    expect(await screen.findByText('RefChecker v0.9.23 is available')).toBeInTheDocument()
    expect(screen.getByText(/you have v0\.9\.22/)).toBeInTheDocument()
    expect(mocks.getUpdateInfo).not.toHaveBeenCalled()
    // No pip/docker instructions in the desktop app.
    expect(screen.queryByText(/pip install/)).toBeNull()
    fireEvent.click(screen.getByText("What's new"))
    expect(screen.getByTestId('update-notes').querySelector('strong')?.textContent).toBe('notes')
  })

  it('renders nothing when the updater reports no update', async () => {
    mocks.invokeTauri.mockResolvedValue(null)
    const { container } = render(<UpdateBanner />)
    await waitFor(() => expect(mocks.invokeTauri).toHaveBeenCalledWith('plugin:updater|check'))
    expect(container.innerHTML).toBe('')
  })

  it('"Update and restart" downloads with progress, then relaunches', async () => {
    let resolveInstall
    mocks.invokeTauri.mockImplementation((cmd) => {
      if (cmd === 'plugin:updater|check') return Promise.resolve({ rid: 7, currentVersion: '0.9.22', version: '0.9.23', body: '' })
      if (cmd === 'plugin:updater|download_and_install') return new Promise((r) => { resolveInstall = r })
      return Promise.resolve(null)
    })
    render(<UpdateBanner />)
    fireEvent.click(await screen.findByText('Update and restart'))
    await waitFor(() => expect(mocks.invokeTauri).toHaveBeenCalledWith(
      'plugin:updater|download_and_install', expect.objectContaining({ rid: 7 }),
    ))
    const channel = mocks.channels[0]
    act(() => {
      channel.onmessage({ event: 'Started', data: { contentLength: 200 } })
      channel.onmessage({ event: 'Progress', data: { chunkLength: 50 } })
    })
    expect(screen.getByTestId('update-progress').textContent).toBe('Downloading… 25%')
    await act(async () => {
      channel.onmessage({ event: 'Finished' })
      resolveInstall()
    })
    await waitFor(() => expect(mocks.invokeTauri).toHaveBeenCalledWith('plugin:process|restart'))
  })

  it('surfaces an install failure and lets the user retry', async () => {
    mocks.invokeTauri.mockImplementation(async (cmd) => {
      if (cmd === 'plugin:updater|check') return { rid: 7, currentVersion: '0.9.22', version: '0.9.23', body: '' }
      if (cmd === 'plugin:updater|download_and_install') throw new Error('bad signature')
      return null
    })
    render(<UpdateBanner />)
    fireEvent.click(await screen.findByText('Update and restart'))
    expect(await screen.findByText('Update failed: bad signature')).toBeInTheDocument()
    expect(screen.getByText('Update and restart').closest('button')).not.toBeDisabled()
    expect(mocks.invokeTauri).not.toHaveBeenCalledWith('plugin:process|restart')
  })
})
