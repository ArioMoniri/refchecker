import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import WatermarkPanel from './WatermarkPanel'

const NOT_CHECKED = [
  { provider: 'google-synthid', label: 'Google SynthID Detector (Gemini text)', reason: 'requires vendor-approved access — not publicly available' },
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
      not_checked: NOT_CHECKED,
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

  it('names the vendor detectors that were not checked and why', () => {
    render(<WatermarkPanel result={{ checks: [], not_checked: NOT_CHECKED }} />)
    expect(screen.getByText(/Google SynthID Detector \(Gemini text\), Anthropic \(Claude text\)/)).toBeInTheDocument()
    expect(screen.getByText(/requires vendor-approved access — not publicly available/)).toBeInTheDocument()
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
    expect(screen.getByText(/not available — This check has no PDF file\./)).toBeInTheDocument()
  })
})
