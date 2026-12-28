import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ProgressTrack from './ProgressTrack'
import { shareFromMessage } from '../../utils/progress'
import StatusMark from './StatusMark'

describe('ProgressTrack', () => {
  it('shows a measured share and says it', () => {
    render(<ProgressTrack value={0.43} label="Model download" />)
    const bar = screen.getByRole('progressbar', { name: 'Model download' })
    expect(bar).toHaveAttribute('aria-valuenow', '43')
    expect(bar.firstChild.style.transform).toBe('scaleX(0.43)')
    expect(bar).not.toHaveClass('rc-progress-busy')
  })

  it('states no value when none was measured', () => {
    render(<ProgressTrack value={shareFromMessage('Downloading… 12 MB')} label="Model download" />)
    const bar = screen.getByRole('progressbar', { name: 'Model download' })
    expect(bar).not.toHaveAttribute('aria-valuenow')
    expect(bar).toHaveClass('rc-progress-busy')
  })

  it('reads the percentage the backend reports', () => {
    expect(shareFromMessage('Downloading… 430 / 1000 MB (43%)')).toBe(0.43)
    expect(shareFromMessage(undefined)).toBeNull()
  })
})

describe('StatusMark motion', () => {
  const svg = (container) => container.querySelector('svg')

  it('settles only when a check in progress gets its verdict', () => {
    const { container, rerender } = render(<StatusMark status="verified" />)
    expect(svg(container)).not.toHaveClass('rc-mark-settle')
    rerender(<StatusMark status="error" />)
    expect(svg(container)).not.toHaveClass('rc-mark-settle')
    rerender(<StatusMark status="checking" />)
    expect(svg(container)).toHaveClass('animate-spin')
    rerender(<StatusMark status="verified" />)
    expect(svg(container)).toHaveClass('rc-mark-settle')
  })
})
