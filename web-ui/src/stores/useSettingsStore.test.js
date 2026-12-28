import { afterEach, describe, expect, it, vi } from 'vitest'
import { useSettingsStore } from './useSettingsStore'

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body })

describe('useSettingsStore.updateSetting', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('shows why the server refused a value and restores only that setting', async () => {
    useSettingsStore.setState({ settings: { a: { value: '1' }, b: { value: '1' } }, error: null })
    let refuse
    vi.stubGlobal('fetch', vi.fn((url) => (url.endsWith('/a')
      ? new Promise((resolve) => { refuse = () => resolve(reply(409, { detail: 'Set by the environment.' })) })
      : Promise.resolve(reply(200, { value: '2' })))))
    const failing = useSettingsStore.getState().updateSetting('a', '9')
    await useSettingsStore.getState().updateSetting('b', '2')
    refuse()
    await failing
    const { settings, error } = useSettingsStore.getState()
    expect(settings.a.value).toBe('1')
    expect(settings.b.value).toBe('2')
    expect(error).toBe('Set by the environment.')
  })
})
