import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import HistoryItem from './HistoryItem'

const item = (extra) => ({ id: 7, paper_title: 'Example paper', status: 'completed', total_refs: 30, processed_refs: 30, ...extra })

describe('HistoryItem', () => {
  it('drops the delete question on Escape and when focus leaves the row', () => {
    render(<><HistoryItem item={item()} /><button type="button">elsewhere</button></>)
    const ask = () => fireEvent.click(screen.getByRole('button', { name: 'Delete Example paper' }))

    ask()
    const keep = screen.getByRole('button', { name: 'Keep' })
    expect(keep).toHaveFocus()
    fireEvent.keyDown(keep, { key: 'Escape' })
    expect(screen.queryByRole('button', { name: 'Keep' })).toBeNull()

    ask()
    // Moving to "Keep" is still inside the question.
    fireEvent.blur(screen.getByRole('button', { name: 'Delete' }), { relatedTarget: screen.getByRole('button', { name: 'Keep' }) })
    expect(screen.getByRole('button', { name: 'Keep' })).toBeInTheDocument()
    fireEvent.blur(screen.getByRole('button', { name: 'Delete' }), { relatedTarget: screen.getByText('elsewhere') })
    expect(screen.queryByRole('button', { name: 'Keep' })).toBeNull()
  })

  it('says how many references an interrupted run checked', () => {
    render(<HistoryItem item={item({ processed_refs: 10 })} />)
    expect(screen.getByText('10 of 30 refs checked')).toBeInTheDocument()
  })
})
