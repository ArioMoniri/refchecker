import { describe, it, expect } from 'vitest'
import { redactText } from './redact'
import { useDebugStore } from '../stores/useDebugStore'

describe('redactText', () => {
  const key = '0123456789abcdef0123456789abcdef'

  it('removes keys of any shape from request data', () => {
    const body = JSON.stringify({ provider: 'azure', api_key: key, model: 'm-1' })
    for (const text of [body, JSON.stringify({ config: { data: body } }), JSON.stringify([JSON.stringify({ data: body })])]) {
      const clean = redactText(text)
      expect(clean).not.toContain(key)
      expect(clean).toContain('m-1')
    }
  })

  it('removes key values standing alone in text', () => {
    expect(redactText('bad key sk-abcdefghijkl')).toBe('bad key sk-***REDACTED***')
    expect(redactText(`key AIza${'x'.repeat(35)} refused`)).toBe('key ***REDACTED*** refused')
  })

  it('keeps token counts', () => {
    expect(redactText('{"total_tokens": 12}')).toBe('{"total_tokens": 12}')
  })

  it('is applied to the debug log', () => {
    useDebugStore.setState({ isEnabled: true, logs: [] })
    useDebugStore.getState().addLog('ERROR', 'Test', 'failed', { config: { data: JSON.stringify({ api_key: key }) } })
    expect(useDebugStore.getState().logs[0].data).not.toContain(key)
    useDebugStore.setState({ isEnabled: false, logs: [] })
  })
})
