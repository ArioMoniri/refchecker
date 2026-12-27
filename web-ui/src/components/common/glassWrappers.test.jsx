import { act, useState } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import GlassBar from './GlassBar'
import GlassDialog from './GlassDialog'
import GlassMenu, { MenuItem } from './GlassMenu'
import SegmentedControl from './SegmentedControl'
import lazyPanel from './lazyPanel'
import { useConfirm } from './useConfirm'

// The worst case for the chrome: the glass engine fails on every render.
vi.mock('glisse', async (original) => ({
  ...(await original()),
  Glass: () => { throw new Error('no glass here') },
}))

let consoleError
beforeEach(() => { consoleError = vi.spyOn(console, 'error').mockImplementation(() => {}) })
afterEach(() => consoleError.mockRestore())

describe('chrome keeps working when glass fails', () => {
  it('GlassBar shows its controls', () => {
    render(<GlassBar as="header" aria-label="Top bar"><button type="button">Settings</button></GlassBar>)
    expect(within(screen.getByRole('banner', { name: 'Top bar' })).getByRole('button', { name: 'Settings' })).toBeVisible()
  })

  it('GlassMenu opens, moves with the arrow keys, runs the item and gives focus back', async () => {
    const onSelect = vi.fn()
    render(
      <GlassMenu label="Export" trigger={(props) => <button type="button" {...props}>Export</button>}>
        {(close) => (
          <>
            <MenuItem>Markdown</MenuItem>
            <MenuItem onClick={() => { onSelect(); close() }}>CSV</MenuItem>
          </>
        )}
      </GlassMenu>,
    )
    const trigger = screen.getByRole('button', { name: 'Export' })
    fireEvent.click(trigger)
    const menu = await screen.findByRole('menu', { name: 'Export' })
    expect(menu.closest('main')).toBeNull()
    const [first, second] = within(menu).getAllByRole('menuitem')
    await waitFor(() => expect(first).toHaveFocus())
    fireEvent.keyDown(first, { key: 'ArrowDown' })
    expect(second).toHaveFocus()
    fireEvent.click(second)
    expect(onSelect).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByRole('menu')).toBeNull())
    expect(trigger).toHaveFocus()
  })

  it('GlassDialog has a name, closes on Escape and returns focus', async () => {
    function Page() {
      const [open, setOpen] = useState(false)
      return (
        <>
          <button type="button" onClick={() => setOpen(true)}>Open</button>
          <GlassDialog open={open} onOpenChange={setOpen} title="Settings" footer={<button type="button">Save</button>}>Body text</GlassDialog>
        </>
      )
    }
    render(<Page />)
    const trigger = screen.getByRole('button', { name: 'Open' })
    trigger.focus()
    fireEvent.click(trigger)
    const dialog = screen.getByRole('dialog', { name: 'Settings' })
    expect(within(dialog).getByText('Body text')).toBeVisible()
    expect(dialog.contains(document.activeElement)).toBe(true)
    fireEvent.keyDown(document.activeElement, { key: 'Escape' })
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(trigger).toHaveFocus()
  })

  it('Escape closes only the topmost layer', () => {
    const outer = vi.fn()
    const inner = vi.fn()
    render(
      <>
        <GlassDialog open onOpenChange={outer} title="Outer">One</GlassDialog>
        <GlassDialog open onOpenChange={inner} title="Inner">Two</GlassDialog>
      </>,
    )
    fireEvent.keyDown(document.activeElement, { key: 'Escape' })
    expect(inner).toHaveBeenCalledWith(false)
    expect(outer).not.toHaveBeenCalled()
  })
})

describe('SegmentedControl', () => {
  function Tabs(props) {
    const [value, setValue] = useState('a')
    return <SegmentedControl aria-label="View" value={value} onValueChange={setValue}
      items={[{ value: 'a', label: 'First', count: 3 }, { value: 'b', label: 'Second', disabled: true }, { value: 'c', label: 'Third' }]} {...props} />
  }

  it('moves tabs with the arrow keys and skips a disabled one', () => {
    render(<Tabs semantics="tabs" />)
    const first = screen.getByRole('tab', { name: /First/ })
    expect(first).toHaveAttribute('aria-selected', 'true')
    fireEvent.keyDown(first, { key: 'ArrowRight' })
    const third = screen.getByRole('tab', { name: 'Third' })
    expect(third).toHaveAttribute('aria-selected', 'true')
    expect(third).toHaveFocus()
  })

  it('offers radio and plain button roles', () => {
    const { unmount } = render(<Tabs semantics="radio" />)
    expect(screen.getByRole('radio', { name: /First/ })).toHaveAttribute('aria-checked', 'true')
    unmount()
    render(<Tabs />)
    fireEvent.click(screen.getByRole('button', { name: 'Third' }))
    expect(screen.getByRole('button', { name: 'Third' })).toHaveAttribute('aria-pressed', 'true')
  })
})

describe('useConfirm', () => {
  function Page({ onAnswer }) {
    const [confirm, dialog] = useConfirm()
    return (
      <>
        {dialog}
        <button type="button" onClick={async () => onAnswer(await confirm({ title: 'Delete this run?', actionLabel: 'Delete run', destructive: true }))}>Delete</button>
      </>
    )
  }

  it('answers yes or no, and starts on Cancel', async () => {
    const onAnswer = vi.fn()
    render(<Page onAnswer={onAnswer} />)
    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    const cancel = await screen.findByRole('button', { name: 'Cancel' })
    await waitFor(() => expect(cancel).toHaveFocus())
    fireEvent.click(cancel)
    await waitFor(() => expect(onAnswer).toHaveBeenLastCalledWith(false))

    fireEvent.click(screen.getByRole('button', { name: 'Delete' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Delete run' }))
    await waitFor(() => expect(onAnswer).toHaveBeenLastCalledWith(true))
  })
})

describe('lazyPanel', () => {
  it('says when a chunk did not load and loads it on Retry', async () => {
    let calls = 0
    const Panel = lazyPanel(() => {
      calls += 1
      return calls === 1 ? Promise.reject(new Error('network')) : Promise.resolve({ default: () => <p>Loaded panel</p> })
    })
    await act(async () => { render(<Panel />) })
    expect(await screen.findByText('This panel did not load')).toBeVisible()
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: 'Retry' })) })
    expect(await screen.findByText('Loaded panel')).toBeVisible()
  })
})
