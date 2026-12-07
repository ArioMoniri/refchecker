import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  reportCrash: vi.fn(),
}))

vi.mock('../../utils/crashReporter', () => ({
  reportCrash: mocks.reportCrash,
  crashReportToText: (r) => JSON.stringify(r, null, 2),
}))

vi.mock('../../utils/logger', () => ({
  logger: { info: vi.fn(), warn: vi.fn(), error: vi.fn(), debug: vi.fn() },
}))

import ErrorBoundary from './ErrorBoundary'

function Boom() {
  throw new Error('render exploded')
}

describe('ErrorBoundary crash reports', () => {
  let consoleError
  beforeEach(() => {
    mocks.reportCrash.mockReset()
    consoleError = vi.spyOn(console, 'error').mockImplementation(() => {})
    Object.assign(navigator, { clipboard: { writeText: vi.fn(async () => {}) } })
  })
  afterEach(() => consoleError.mockRestore())

  it('reports the render crash with its component stack and offers Copy report', async () => {
    mocks.reportCrash.mockResolvedValue({ saved: true, id: 'r1', report: { id: 'r1', message: 'render exploded' } })
    render(<ErrorBoundary><Boom /></ErrorBoundary>)
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('crash-saved')).toHaveTextContent('A crash report was saved'))
    const call = mocks.reportCrash.mock.calls[0][0]
    expect(call.kind).toBe('react')
    expect(call.error.message).toBe('render exploded')
    expect(call.componentStack).toContain('Boom')
    fireEvent.click(screen.getByRole('button', { name: 'Copy report' }))
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled())
    expect(navigator.clipboard.writeText.mock.calls[0][0]).toContain('"id": "r1"')
  })

  it('still offers Copy report when the backend could not save it', async () => {
    mocks.reportCrash.mockResolvedValue({ saved: false, id: null, report: null, payload: { message: 'render exploded' } })
    render(<ErrorBoundary><Boom /></ErrorBoundary>)
    await waitFor(() => expect(screen.getByRole('button', { name: 'Copy report' })).toBeInTheDocument())
    expect(screen.queryByTestId('crash-saved')).toBeNull()
  })

  it('keeps the fallback screen working if reporting throws', () => {
    mocks.reportCrash.mockImplementation(() => { throw new Error('reporter broke') })
    render(<ErrorBoundary><Boom /></ErrorBoundary>)
    expect(screen.getByText('Something went wrong')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })
})
