import { afterEach, describe, expect, it, vi } from 'vitest'
import { openExternal } from './tauriBridge'

afterEach(() => { delete window.__TAURI_INTERNALS__; vi.restoreAllMocks() })

describe('openExternal', () => {
  it.each(['file:///Applications/Example.app', 'file://host.example/share/a.exe', 'javascript:alert(1)', 'smb://host.example/a'])(
    'does not open %s, which a reference list can contain', async (url) => {
      const invoke = vi.fn()
      const open = vi.spyOn(window, 'open').mockReturnValue(null)
      await openExternal(url)
      window.__TAURI_INTERNALS__ = { invoke }
      await openExternal(url)
      expect(invoke).not.toHaveBeenCalled()
      expect(open).not.toHaveBeenCalled()
    })

  it('opens a web address in the browser of the computer', async () => {
    const invoke = vi.fn()
    window.__TAURI_INTERNALS__ = { invoke }
    await openExternal('https://doi.org/10.5555/example.1')
    expect(invoke).toHaveBeenCalledWith('plugin:shell|open', { path: 'https://doi.org/10.5555/example.1' })
  })
})
