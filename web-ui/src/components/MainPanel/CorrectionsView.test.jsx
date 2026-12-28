import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'

// API layer — addReferenceToCheck is the only call the add form makes (plus a
// best-effort verify which we no-op). The real useReferenceActions hook runs.
const addReferenceToCheck = vi.hoisted(() => vi.fn())
const verifyReferenceInCheck = vi.hoisted(() => vi.fn())
vi.mock('../../utils/api', () => ({
  addReferenceToCheck,
  verifyReferenceInCheck,
  removeReferenceFromCheck: vi.fn(),
  suggestAlternativeReference: vi.fn(),
}))

// Zustand stores — each hook applies the selector to a static mock state and
// exposes a matching getState(). selectedCheckId is truthy so the add form is
// enabled and handleAddRef proceeds to the API call. Built inside vi.hoisted so
// the helper is available to the hoisted vi.mock factories below.
const { historyState, checkState, styleState, mkStore } = vi.hoisted(() => {
  const mkStore = (state) => {
    const hook = (selector) => (selector ? selector(state) : state)
    hook.getState = () => state
    return hook
  }
  return {
    historyState: {
      selectedCheckId: 5,
      selectCheck: vi.fn().mockResolvedValue(undefined),
      optimisticApplyCorrection: vi.fn(),
      optimisticRevertCorrection: vi.fn(),
      optimisticRemoveReference: vi.fn(),
    },
    checkState: {
      statusFilter: [],
      references: [],
      removeReference: vi.fn(),
      restoreReference: vi.fn(),
      applyCorrectionInStore: vi.fn(),
      revertCorrectionInStore: vi.fn(),
    },
    styleState: { format: 'apa', setFormat: vi.fn(), styleOptions: {}, setStyleOptions: vi.fn() },
    mkStore,
  }
})
vi.mock('../../stores/useHistoryStore', () => ({ useHistoryStore: mkStore(historyState) }))
vi.mock('../../stores/useCheckStore', () => ({ useCheckStore: mkStore(checkState) }))
vi.mock('../../stores/useStyleStore', () => ({ useStyleStore: mkStore(styleState) }))

import CorrectionsView from './CorrectionsView'

// One flagged reference so `categorized` is non-empty and the toolbar (which
// hosts the "Add reference" toggle) renders instead of the empty state.
const FLAGGED_REFS = [{
  id: 'ref-1', index: 0, title: 'A Flagged Reference', status: 'error',
  errors: [{ error_type: 'doi', error_details: 'DOI mismatch' }],
  warnings: [], suggestions: [],
}]

let alertSpy
beforeEach(() => {
  addReferenceToCheck.mockReset()
  verifyReferenceInCheck.mockReset().mockResolvedValue({ data: {} })
  alertSpy = vi.spyOn(window, 'alert').mockImplementation(() => {})
})
afterEach(() => { alertSpy.mockRestore() })

const openAddForm = async () => {
  // The "Add reference" toggle button reveals the manual-add form.
  fireEvent.click(screen.getByRole('button', { name: 'Add reference' }))
  fireEvent.click(screen.getByRole('button', { name: 'Manual entry' }))
  return screen.findByPlaceholderText('Title')
}

describe('CorrectionsView — references without a correction', () => {
  const unverified = (id, extra) => ({
    id, index: Number(id.slice(-1)), title: `Imaginary ${id}`, status: 'unverified', warnings: [], suggestions: [],
    errors: [{ error_type: 'unverified', error_details: 'Paper not found by any checker' }], ...extra,
  })

  it('leaves out references nothing was searched for', () => {
    render(<CorrectionsView isCheckComplete references={[
      ...FLAGGED_REFS, unverified('ref-2', { unverified_kind: 'not_a_public_work' }),
      unverified('ref-3', { unverified_kind: 'unparsed_reference' }),
    ]} />)
    expect(screen.getByText(/of 1 flagged shown/)).toBeInTheDocument()
    expect(screen.queryByText(/Imaginary ref-2/)).toBeNull()
  })

  it('numbers references as the reference cards do, from 1', () => {
    render(<CorrectionsView isCheckComplete references={[...FLAGGED_REFS, unverified('ref-4')]} />)
    expect(screen.getByTitle('A Flagged Reference')).toHaveTextContent('[1] A Flagged Reference')
    expect(screen.getByTitle('Imaginary ref-4')).toHaveTextContent('[5] Imaginary ref-4')
  })

  it('offers no fix when nothing would change, and says why a work may be missing', () => {
    render(<CorrectionsView isCheckComplete references={[
      unverified('ref-4', { unverified_kind: 'not_indexed_expected', unverified_reason: 'Not found. The sources searched often do not hold this.' }),
    ]} />)
    expect(screen.queryByRole('button', { name: 'Apply fix' })).toBeNull()
    expect(screen.getByText('No correction to suggest')).toBeInTheDocument()
    expect(screen.getByText(/The sources searched often do not hold this/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Apply all visible' }))
    expect(verifyReferenceInCheck).not.toHaveBeenCalled()
  })
})

describe('CorrectionsView — R17 add-form 409 duplicate surfacing', () => {
  it('shows "already reference [N]" when the backend rejects the manual add with 409', async () => {
    const err = new Error('Request failed with status code 409')
    err.response = { status: 409, data: { duplicate: true, existing_index: 4, message: 'Already reference [4] in this check.' } }
    addReferenceToCheck.mockRejectedValue(err)

    render(<CorrectionsView references={FLAGGED_REFS} isCheckComplete={true} />)
    const titleInput = await openAddForm()
    fireEvent.change(titleInput, { target: { value: 'Attention Is All You Need' } })
    fireEvent.click(screen.getByText('Add to this check'))

    // Shown in the page, next to the list, not in a browser alert.
    expect(await screen.findByRole('status')).toHaveTextContent(/already reference \[4\]/i)
    // The friendly duplicate message wins over the generic failure.
    expect(screen.queryByText(/couldn't add the reference/i)).toBeNull()
    expect(alertSpy).not.toHaveBeenCalled()
  })

  it('a successful add shows no message (no false duplicate path)', async () => {
    addReferenceToCheck.mockResolvedValue({ data: { reference: { id: 'manual-1' }, inserted_index: 2 } })

    render(<CorrectionsView references={FLAGGED_REFS} isCheckComplete={true} />)
    const titleInput = await openAddForm()
    fireEvent.change(titleInput, { target: { value: 'A Genuinely New Work' } })
    fireEvent.click(screen.getByText('Add to this check'))

    await waitFor(() => expect(addReferenceToCheck).toHaveBeenCalled())
    expect(alertSpy).not.toHaveBeenCalled()
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('says what failed and why when the server refuses', async () => {
    const err = new Error('Request failed')
    err.response = { status: 500, data: { detail: 'The database is locked.' } }
    addReferenceToCheck.mockRejectedValue(err)

    render(<CorrectionsView references={FLAGGED_REFS} isCheckComplete={true} />)
    fireEvent.change(await openAddForm(), { target: { value: 'Example work' } })
    fireEvent.click(screen.getByText('Add to this check'))

    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't add the reference. The database is locked.")
  })
})
