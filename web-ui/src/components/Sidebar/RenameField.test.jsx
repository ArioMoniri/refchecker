import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import RenameField from './RenameField'

const field = () => screen.getByLabelText('Check label')
const show = () => {
  const props = { onSave: vi.fn(), onCancel: vi.fn() }
  render(<RenameField value="Old" label="Check label" {...props} />)
  fireEvent.change(field(), { target: { value: ' New ' } })
  return props
}

it('saves once with Enter, although the field then loses focus', () => {
  const { onSave } = show()
  fireEvent.keyDown(field(), { key: 'Enter' })
  fireEvent.blur(field())
  expect(onSave.mock.calls).toEqual([['New']])
})

it('never saves after Escape', () => {
  const { onSave, onCancel } = show()
  fireEvent.keyDown(field(), { key: 'Escape' })
  fireEvent.blur(field())
  expect(onSave).not.toHaveBeenCalled()
  expect(onCancel).toHaveBeenCalledTimes(1)
})
