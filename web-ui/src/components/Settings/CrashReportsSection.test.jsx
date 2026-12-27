import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const mocks = vi.hoisted(() => ({
  getCrashReports: vi.fn(),
  getCrashReport: vi.fn(),
  deleteCrashReport: vi.fn(),
  deleteAllCrashReports: vi.fn(),
  openExternal: vi.fn(),
}))

vi.mock('../../utils/api', () => ({
  getCrashReports: mocks.getCrashReports,
  getCrashReport: mocks.getCrashReport,
  deleteCrashReport: mocks.deleteCrashReport,
  deleteAllCrashReports: mocks.deleteAllCrashReports,
}))

vi.mock('../../utils/tauriBridge', () => ({
  isTauri: () => false,
  openExternal: mocks.openExternal,
}))

import CrashReportsSection from './CrashReportsSection'

const REPORTS = [
  { id: 'r1', timestamp: '2026-12-07T10:00:00Z', last_seen: '2026-12-07T10:05:00Z', count: 3, source: 'backend',
    exception_type: 'KeyError', message: 'missing', refchecker_version: '3.3.0' },
  { id: 'r2', timestamp: '2026-12-07T09:00:00Z', count: 1, source: 'desktop',
    exception_type: 'TypeError', message: 'x is undefined' },
]

function listing(reports = REPORTS) {
  return { data: { reports, enabled: true, directory: '~/.cache/refchecker/crash-reports', issue_repo: 'someone/fork' } }
}

describe('CrashReportsSection', () => {
  beforeEach(() => {
    Object.values(mocks).forEach((m) => m.mockReset())
    mocks.getCrashReports.mockResolvedValue(listing())
    mocks.getCrashReport.mockImplementation(async (id) => ({ data: { id, exception_type: 'KeyError', message: 'missing', traceback: 'tb' } }))
    mocks.deleteCrashReport.mockResolvedValue({ data: { deleted: 1 } })
    mocks.deleteAllCrashReports.mockResolvedValue({ data: { deleted: 2 } })
    Object.assign(navigator, { clipboard: { writeText: vi.fn(async () => {}) } })
  })

  it('lists reports with time, source, error and count', async () => {
    render(<CrashReportsSection />)
    const rows = await screen.findAllByTestId('crash-report-row')
    expect(rows).toHaveLength(2)
    expect(rows[0]).toHaveTextContent('backend')
    expect(rows[0]).toHaveTextContent('KeyError: missing')
    expect(rows[0]).toHaveTextContent('×3')
    expect(rows[1]).toHaveTextContent('desktop')
    expect(screen.getByText(/Nothing is sent anywhere/)).toBeInTheDocument()
  })

  it('shows an empty state', async () => {
    mocks.getCrashReports.mockResolvedValue(listing([]))
    render(<CrashReportsSection />)
    expect(await screen.findByText('No crash reports saved.')).toBeInTheDocument()
  })

  it('views and copies a report', async () => {
    render(<CrashReportsSection />)
    await screen.findAllByTestId('crash-report-row')
    fireEvent.click(screen.getAllByRole('button', { name: 'View' })[0])
    expect(await screen.findByTestId('crash-report-json')).toHaveTextContent('"traceback": "tb"')
    fireEvent.click(screen.getAllByRole('button', { name: 'Copy' })[0])
    await waitFor(() => expect(navigator.clipboard.writeText).toHaveBeenCalled())
    expect(navigator.clipboard.writeText.mock.calls[0][0]).toContain('"id": "r1"')
  })

  it('deletes one and all reports', async () => {
    render(<CrashReportsSection />)
    await screen.findAllByTestId('crash-report-row')
    fireEvent.click(screen.getAllByRole('button', { name: 'Delete' })[1])
    await waitFor(() => expect(mocks.deleteCrashReport).toHaveBeenCalledWith('r2'))
    fireEvent.click(screen.getByRole('button', { name: 'Delete all' }))
    expect(mocks.deleteAllCrashReports).not.toHaveBeenCalled()
    fireEvent.click(await screen.findByRole('button', { name: 'Delete reports' }))
    await waitFor(() => expect(mocks.deleteAllCrashReports).toHaveBeenCalled())
    expect(mocks.getCrashReports.mock.calls.length).toBeGreaterThanOrEqual(3)
  })

  it('Report on GitHub copies the report and opens a prefilled issue for the update repo', async () => {
    render(<CrashReportsSection />)
    await screen.findAllByTestId('crash-report-row')
    fireEvent.click(screen.getAllByRole('button', { name: 'Report on GitHub' })[0])
    await waitFor(() => expect(mocks.openExternal).toHaveBeenCalled())
    expect(navigator.clipboard.writeText).toHaveBeenCalled()
    const url = new URL(mocks.openExternal.mock.calls[0][0])
    expect(url.pathname).toBe('/someone/fork/issues/new')
    expect(url.searchParams.get('title')).toBe('Crash report: KeyError: missing')
    expect(url.searchParams.get('body')).not.toContain('"traceback"')
  })

  it('shows the server error (e.g. 403 for non-admins) instead of crashing', async () => {
    mocks.getCrashReports.mockRejectedValue({ response: { data: { detail: 'Admin required' } } })
    render(<CrashReportsSection />)
    expect(await screen.findByText('Admin required')).toBeInTheDocument()
  })
})
