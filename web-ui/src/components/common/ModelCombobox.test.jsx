import { useState } from 'react'
import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import ModelCombobox from './ModelCombobox'

const ENTRIES = [
  { id: 'gpt-6.2-astra', display_name: 'GPT-6.2 Astra', created: '2026-11-02', context_window: 1000000 },
  { id: 'gpt-6-luna', display_name: 'gpt-6-luna', created: '2026-05-20', context_window: 400000 },
  { id: 'claude-sonnet-5-5', display_name: 'Claude Sonnet 5.5', created: null, context_window: null },
]

function Harness({ onChange = () => {}, initial = '', ...props }) {
  const [value, setValue] = useState(initial)
  return (
    <ModelCombobox
      id="model"
      value={value}
      onChange={(next) => { setValue(next); onChange(next) }}
      entries={ENTRIES}
      {...props}
    />
  )
}

describe('ModelCombobox', () => {
  it('lists every entry with its details when focused', () => {
    render(<Harness source="live" />)
    const input = screen.getByRole('combobox')
    expect(screen.queryByRole('listbox')).toBeNull()

    fireEvent.focus(input)

    expect(screen.getAllByRole('option').map(o => o.getAttribute('aria-label'))).toEqual([
      'gpt-6.2-astra', 'gpt-6-luna', 'claude-sonnet-5-5',
    ])
    expect(screen.getByText('GPT-6.2 Astra')).toBeTruthy()
    expect(screen.getByText('2026-11-02 · 1M ctx')).toBeTruthy()
    expect(screen.getByText('2026-05-20 · 400K ctx')).toBeTruthy()
  })

  it('filters by id or display name as the user types', () => {
    render(<Harness source="live" />)
    const input = screen.getByRole('combobox')

    fireEvent.change(input, { target: { value: 'sonnet' } })
    expect(screen.getAllByRole('option').map(o => o.getAttribute('aria-label'))).toEqual(['claude-sonnet-5-5'])

    fireEvent.change(input, { target: { value: 'ASTRA' } })
    expect(screen.getAllByRole('option').map(o => o.getAttribute('aria-label'))).toEqual(['gpt-6.2-astra'])
  })

  it('picks a suggestion with the mouse or the keyboard', () => {
    const onChange = vi.fn()
    render(<Harness source="live" onChange={onChange} />)
    const input = screen.getByRole('combobox')

    fireEvent.focus(input)
    fireEvent.mouseDown(screen.getByRole('option', { name: 'gpt-6-luna' }))
    expect(onChange).toHaveBeenLastCalledWith('gpt-6-luna')
    expect(input.value).toBe('gpt-6-luna')
    expect(screen.queryByRole('listbox')).toBeNull()

    fireEvent.keyDown(input, { key: 'ArrowDown' }) // reopen
    fireEvent.keyDown(input, { key: 'ArrowDown' }) // first option
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).toHaveBeenLastCalledWith('gpt-6.2-astra')
  })

  it('keeps a model id that is not in the list', () => {
    const onChange = vi.fn()
    render(<Harness source="live" onChange={onChange} />)
    const input = screen.getByRole('combobox')

    fireEvent.change(input, { target: { value: 'gpt-7-released-tomorrow' } })

    expect(onChange).toHaveBeenLastCalledWith('gpt-7-released-tomorrow')
    expect(input.value).toBe('gpt-7-released-tomorrow')
    expect(screen.queryAllByRole('option')).toHaveLength(0)
    expect(screen.getByText(/is not in the list and will be used as typed/)).toBeTruthy()
  })

  it('says whether the list is live or the fallback', () => {
    const { rerender } = render(<ModelCombobox id="model" value="" onChange={() => {}} entries={ENTRIES} source="live" />)
    expect(screen.getByTestId('model-list-source').textContent).toBe('Live list')

    rerender(
      <ModelCombobox
        id="model" value="" onChange={() => {}} entries={ENTRIES}
        source="fallback" error="401 Unauthorized"
      />,
    )
    expect(screen.getByTestId('model-list-source').textContent).toBe('Fallback list')
    expect(screen.getByText(/newer models may be missing/)).toBeTruthy()
    expect(screen.getByText('Live lookup failed: 401 Unauthorized')).toBeTruthy()

    rerender(<ModelCombobox id="model" value="" onChange={() => {}} entries={[]} source={null} />)
    expect(screen.queryByTestId('model-list-source')).toBeNull()
  })

  it('refreshes on demand and blocks repeat clicks while loading', () => {
    const onRefresh = vi.fn()
    const { rerender } = render(
      <ModelCombobox id="model" value="" onChange={() => {}} entries={ENTRIES} source="live" onRefresh={onRefresh} />,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Refresh' }))
    expect(onRefresh).toHaveBeenCalledTimes(1)

    rerender(
      <ModelCombobox id="model" value="" onChange={() => {}} entries={ENTRIES} source="live" onRefresh={onRefresh} loading />,
    )
    expect(screen.getByRole('button', { name: 'Loading…' }).disabled).toBe(true)
    expect(screen.getByTestId('model-list-source').textContent).toBe('Loading…')
  })

  it('accepts plain id strings', () => {
    render(<ModelCombobox id="model" value="" onChange={() => {}} entries={['a-model', 'b-model', 'a-model']} source="live" />)
    fireEvent.focus(screen.getByRole('combobox'))
    expect(screen.getAllByRole('option')).toHaveLength(2)
  })

  it('marks the server default and describes each option', () => {
    render(<Harness source="live" defaultModel="gpt-6-luna" />)
    fireEvent.focus(screen.getByRole('combobox'))
    expect(screen.getByRole('option', { name: 'gpt-6-luna' })).toHaveAccessibleDescription(/Default.*2026-05-20 · 400K ctx/)
    expect(screen.getAllByText('Default')).toHaveLength(1)
    // Nothing is said about facts the provider did not report.
    expect(screen.getByRole('option', { name: 'claude-sonnet-5-5' })).toHaveAccessibleDescription('Claude Sonnet 5.5')
  })

  it('jumps with Home and End and wraps upwards', () => {
    const onChange = vi.fn()
    render(<Harness source="live" onChange={onChange} />)
    const input = screen.getByRole('combobox')
    fireEvent.focus(input)
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).toHaveBeenLastCalledWith('claude-sonnet-5-5')
    fireEvent.keyDown(input, { key: 'ArrowDown' })
    fireEvent.keyDown(input, { key: 'ArrowUp' })
    fireEvent.keyDown(input, { key: 'Home' })
    fireEvent.keyDown(input, { key: 'Enter' })
    expect(onChange).toHaveBeenLastCalledWith('gpt-6.2-astra')
  })

  it('keeps the list outside a scrolling parent and closes on an outside press', () => {
    const { container } = render(<div style={{ overflow: 'auto' }}><Harness source="live" /></div>)
    fireEvent.focus(screen.getByRole('combobox'))
    expect(container.contains(screen.getByRole('listbox'))).toBe(false)
    fireEvent.mouseDown(document.body)
    expect(screen.queryByRole('listbox')).toBeNull()
  })
})
