import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

vi.mock('./DocumentViewer', () => ({
  default: ({ spans, focusSpanIndex }) => <div data-testid="viewer">{spans[focusSpanIndex].quote}</div>,
}))

import WatermarkPanel from './WatermarkPanel'

// Results stored by earlier versions still carry this list.
const OLD_NOT_CHECKED = [
  { provider: 'anthropic', label: 'Anthropic (Claude text)', reason: 'requires vendor-approved access — not publicly available' },
]

const check = (over) => ({
  provider: 'synthid-keyed',
  label: 'SynthID-Text (your own keys)',
  profile: { name: 'lab' },
  alpha: 0.001,
  mean_g: 0.59,
  expected_mean_g: 0.5,
  scored_tokens: 800,
  ...over,
})

describe('WatermarkPanel', () => {
  it('renders nothing without a result', () => {
    const { container } = render(<WatermarkPanel result={null} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows a detection with its p-value and the strongest passage', () => {
    render(<WatermarkPanel result={{
      checks: [check({ status: 'detected', p_value: 2.5e-40, best_window: { excerpt: 'the marked passage' } })],
      disclaimer: 'Advisory text.',
    }} />)
    expect(screen.getByText('Watermark detected')).toBeInTheDocument()
    expect(screen.getByText(/p = 2\.5e-40/)).toBeInTheDocument()
    expect(screen.getByText(/the marked passage/)).toBeInTheDocument()
    expect(screen.getByText('Advisory text.')).toBeInTheDocument()
  })

  it('says a negative result is not evidence of human authorship', () => {
    render(<WatermarkPanel result={{ checks: [check({ status: 'not_detected', p_value: 0.42 })], not_checked: [] }} />)
    expect(screen.getByText('Not detected')).toBeInTheDocument()
    expect(screen.getByText(/not evidence the text was written by a person/)).toBeInTheDocument()
  })

  it('explains why a check could not run instead of showing a verdict', () => {
    render(<WatermarkPanel result={{
      checks: [check({ status: 'not_checkable', reason: 'too_short', detail: 'Only 12 tokens could be scored; at least 100 are needed.' })],
      not_checked: [],
    }} />)
    expect(screen.getByText('Not checkable')).toBeInTheDocument()
    expect(screen.getByText(/Only 12 tokens/)).toBeInTheDocument()
    expect(screen.queryByText(/p =/)).toBeNull()
  })

  it('shows no placeholder rows for detectors that never ran, even from older stored results', () => {
    render(<WatermarkPanel result={{ checks: [], not_checked: OLD_NOT_CHECKED }} />)
    expect(screen.queryByText(/Not checked/)).toBeNull()
    expect(screen.queryByText(/vendor-approved/)).toBeNull()
  })

  it('shows PDF metadata with the note that it is removable', () => {
    render(<WatermarkPanel result={{
      checks: [],
      not_checked: [],
      pdf_metadata: {
        available: true, creator: 'LaTeX with hyperref', producer: 'pdfTeX-1.40',
        ai_tool_mentions: [], c2pa: { present: true },
        note: 'Metadata is easily removed or forged.',
      },
    }} />)
    expect(screen.getByText('pdfTeX-1.40')).toBeInTheDocument()
    expect(screen.getByText(/C2PA manifest marker is present/)).toBeInTheDocument()
    expect(screen.getByText('Metadata is easily removed or forged.')).toBeInTheDocument()
  })

  it('says when there was no PDF to read', () => {
    render(<WatermarkPanel result={{ checks: [], not_checked: [], pdf_metadata: { available: false, reason: 'no_pdf', detail: 'This check has no PDF file.' } }} />)
    expect(screen.getByText('This check has no PDF file.')).toBeInTheDocument()
  })

  const traces = {
    status: 'found', total: 3, quoted_skipped: 2, note: 'Finding none means nothing.',
    items: [
      { kind: 'token', label: 'Chatbot citation code', level: 'strong', quote: '…Rates fell oaicite:2 in 2021.', page: 4 },
      { kind: 'link', label: 'Link copied from a chatbot', level: 'strong', quote: 'https://example.org/?utm_source=chatgpt.com', page: 9, hidden_link: true },
      { kind: 'placeholder', label: 'Unfilled blank', level: 'check', quote: '[Your University]', line: 12 },
    ],
  }

  it('quotes leftover chatbot text with its place and opens it in the document', async () => {
    render(<WatermarkPanel result={{ checks: [], chatbot_traces: traces }} checkId={5} />)
    expect(screen.getByText('Found in 3 places')).toBeInTheDocument()
    expect(screen.getByText(/Page 4 · Chatbot citation code/)).toBeInTheDocument()
    expect(screen.getByText(/Page 9 \(in the link’s address, not printed\)/)).toBeInTheDocument()
    expect(screen.getByText(/Line 12 of the extracted text · Unfilled blank \(can have another cause\)/)).toBeInTheDocument()
    expect(screen.getByText(/2 more in quotation marks/)).toBeInTheDocument()
    const buttons = screen.getAllByText('View in document')
    expect(buttons).toHaveLength(2)                    // a hidden address cannot be shown
    fireEvent.click(buttons[1])
    expect(await screen.findByTestId('viewer')).toHaveTextContent('[Your University]')
  })

  it('does not present "none found" as good news', () => {
    render(<WatermarkPanel result={{ checks: [], chatbot_traces: { status: 'none', items: [], total: 0, note: 'Finding none means nothing.' } }} />)
    expect(screen.getByText('None found')).toBeInTheDocument()
    expect(screen.getByText('Finding none means nothing.')).toBeInTheDocument()
  })

  it('shows each Content Credential with its state, and what could not carry one', () => {
    render(<WatermarkPanel result={{
      checks: [],
      pdf_metadata: { available: true, c2pa: { present: true }, note: 'n' },
      content_credentials: {
        available: true, note: 'c', images: { total: 3, checked: 1, not_checkable: 2 },
        items: [
          { state: 'valid', ai_use: 'made or processed with Claude', text: 'A picture on page 1 carries a signature.' },
          { state: 'invalid', text: 'The PDF file does not check out.' }],
      },
    }} />)
    expect(screen.getByText('Signature valid, signer not confirmed')).toBeInTheDocument()
    expect(screen.getByText('Does not check out')).toBeInTheDocument()
    expect(screen.getByText(/2 other pictures cannot carry one/)).toBeInTheDocument()
    expect(screen.queryByText(/was not validated/)).toBeNull()
  })

  it('shows OpenAI’s answer about pictures, or why there is none', () => {
    const { rerender } = render(<WatermarkPanel result={{ checks: [], openai_provenance: {
      status: 'detected', checked: 2, too_small: 1, note: 'n',
      items: [{ page: 3, status: 'detected', marks: [{ type: 'synthid' }] }, { page: 4, status: 'not_detected', marks: [] }] } }} />)
    expect(screen.getByText(/Picture on page 3: SynthID watermark/)).toBeInTheDocument()
    expect(screen.getByText(/2 pictures checked; not sent: 1 too small. The text was not sent/)).toBeInTheDocument()
    rerender(<WatermarkPanel result={{ checks: [], openai_provenance: { status: 'not_checkable', detail: 'No OpenAI API key was given.', items: [] } }} />)
    expect(screen.getByText('No OpenAI API key was given.')).toBeInTheDocument()
  })

  it('lists what cannot be checked, why, and where to ask', () => {
    render(<WatermarkPanel result={{ checks: [], cannot_check: [
      { key: 'claude-text', label: 'Claude’s text watermark', reason: 'Only Anthropic can read it.', link: 'https://example.org/ask', link_label: 'Request access' }] }} />)
    expect(screen.getByText('What cannot be checked, and why')).toBeInTheDocument()
    expect(screen.getByText(/Only Anthropic can read it/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Request access', hidden: true })).toHaveAttribute('href', 'https://example.org/ask')
  })
})
