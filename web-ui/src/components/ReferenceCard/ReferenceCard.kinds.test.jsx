import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ReferenceCard from './ReferenceCard'
import HealthBadge from '../MainPanel/HealthBadge'
import {
  exportDiffAsMarkdown, exportReferenceAsStyle, exportResultsAsCsv, exportResultsAsMarkdown, exportResultsAsPlainText,
} from '../../utils/formatters'
import {
  computeReferenceStats, getEffectiveReferenceStatus, unverifiedChipTitle, applyStatusFilter,
} from '../../utils/referenceStatus'

const NOT_PUBLIC = 'Not a public work: the citation says “personal communication”, so there is no public record to find. It was not searched for and is not flagged.'
const NOT_INDEXED = 'Not found. The sources searched often do not hold this kind of work: it has a report number (EX-12). Check it by hand.'

const notPublic = {
  title: 'Imaginary shunts', status: 'unverified', unverified_kind: 'not_a_public_work', unverified_reason: NOT_PUBLIC,
  errors: [{ error_type: 'unverified', error_details: NOT_PUBLIC }], warnings: [],
}
const notIndexed = {
  title: 'Imaginary barriers', status: 'unverified', unverified_kind: 'not_indexed_expected', unverified_reason: NOT_INDEXED,
  errors: [{ error_type: 'unverified', error_details: 'Paper not found by any checker; no match in CrossRef' }], warnings: [],
}

describe('kinds of unverified references', () => {
  it('shows a work that is not public at once, without a spinner', () => {
    render(<ReferenceCard reference={notPublic} index={0} isCheckComplete={false} />)
    expect(screen.getByText('Unverified')).toBeInTheDocument()
    expect(screen.getByText('Not a public work')).toBeInTheDocument()
    expect(screen.getByText(NOT_PUBLIC)).toBeInTheDocument()
    expect(screen.queryByText(/Could not verify/)).toBeNull()
    expect(screen.queryByText(/LLM/)).toBeNull()
  })

  it('shows why indexes may not hold a work, and what was searched', () => {
    render(<ReferenceCard reference={notIndexed} index={0} isCheckComplete />)
    expect(screen.getByText('Indexing unlikely')).toBeInTheDocument()
    expect(screen.getByText(NOT_INDEXED)).toBeInTheDocument()
    expect(screen.getByText(/no match in CrossRef/)).toBeInTheDocument()
  })

  it('keeps the label of a work that is not public beside a warning', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      ...notPublic, warnings: [{ warning_type: 'year', warning_details: 'Year missing' }],
    }} />)
    expect(screen.getByText('Not a public work')).toBeInTheDocument()
  })

  it('says plainly that a source did not answer', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Imaginary shunts', status: 'unverified', warnings: [], errors: [{ error_type: 'unverified',
        error_details: 'Paper not found by any checker; no match in CrossRef; checker failures: DBLP returned HTTP 202' }],
    }} />)
    expect(screen.getByText(/Some sources did not answer, so this result is incomplete/)).toBeInTheDocument()
  })

  it('never says "not found" when the lookup itself failed', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Imaginary shunts', status: 'error', warnings: [], errors: [{ error_type: 'api_failure', error_details: 'OpenAlex returned HTTP 503' }],
    }} />)
    expect(screen.getByText(/^Could not check: a source did not answer/)).toBeInTheDocument()
    expect(screen.getByText('OpenAlex returned HTTP 503')).toBeInTheDocument()
    expect(screen.queryByText(/not found|Error:/)).toBeNull()
  })

  it('says the same for a lookup that timed out', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Imaginary shunts', status: 'unverified', warnings: [], errors: [{ error_type: 'unverified', error_details: 'Verification timed out' }],
    }} />)
    expect(screen.getByText(/^Could not check: a source did not answer/)).toBeInTheDocument()
    expect(screen.queryByText(/Could not verify/)).toBeNull()
  })

  it('leaves works that are not public out of the health score', () => {
    const verified = { title: 'A', status: 'verified', errors: [], warnings: [] }
    const { rerender } = render(<HealthBadge references={[verified, notPublic]} />)
    expect(screen.getByText('100%')).toBeInTheDocument()
    expect(screen.getByTitle(/1 total · 1 not public, left out/)).toBeInTheDocument()
    rerender(<HealthBadge references={[notPublic]} />)
    expect(screen.getByText('not available')).toBeInTheDocument()
  })

  it('names the kinds in the CSV and counts them in the text report', () => {
    const [header, first, second] = exportResultsAsCsv({ references: [notPublic, notIndexed] }).split('\n')
    expect(header.endsWith(',unverified_kind,unverified_reason,notes')).toBe(true)
    expect(first).toContain('unverified,0,0,') // no error: nothing was searched for
    expect(first).toContain('not_a_public_work')
    expect(second).toContain('unverified,1,0,')
    expect(second).toContain('not_indexed_expected')
    const text = exportResultsAsPlainText({ stats: {}, references: [notPublic, notIndexed] })
    expect(text).toContain('Of which not public works: 1')
    expect(text).toContain('Of which indexing unlikely: 1')
  })

  it('never puts a placeholder in place of a title', () => {
    const untitled = { title: 'Unknown Title', authors: ['Alder B'], year: 2010, venue: 'J Example', status: 'unverified',
      errors: [{ error_type: 'unverified', error_details: 'x' }], warnings: [] }
    for (const style of ['plaintext', 'apa', 'vancouver', 'bibtex']) {
      expect(exportReferenceAsStyle(untitled, style)).not.toContain('Unknown Title')
    }
    const reports = [
      exportResultsAsPlainText({ stats: {}, references: [untitled] }),
      exportResultsAsMarkdown({ stats: {}, references: [untitled] }),
      exportResultsAsCsv({ references: [untitled] }),
      exportDiffAsMarkdown({ references: [untitled] }),
    ]
    reports.forEach(report => expect(report).not.toContain('Unknown Title'))
    expect(reports[0]).toContain('No title found in this citation')
  })

  it('drops the kind when the reference is likely hallucinated', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      ...notIndexed, status: 'hallucination', hallucination_assessment: { verdict: 'LIKELY', explanation: 'No trace.' },
    }} />)
    expect(screen.queryByText('Indexing unlikely')).toBeNull()
    expect(screen.queryByText(NOT_INDEXED)).toBeNull()
  })

  it('says when no title could be read', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Unknown Title', status: 'unverified', unverified_kind: 'unparsed_reference',
      unverified_reason: 'Could not check: no title could be read from this citation. Compare it with the original text.',
      errors: [{ error_type: 'unverified', error_details: 'x' }], original_reference: { raw_text: 'Alder B, Birch C. J Example. 2015;1:1.' },
    }} />)
    expect(screen.getByText('No title found in this citation')).toBeInTheDocument()
    expect(screen.getByText(/^Could not check: no title/)).toBeInTheDocument()
  })

  it('renders a check saved before these fields existed as before', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Imaginary shunts', status: 'unverified', errors: [{ error_type: 'unverified', error_details: 'Paper not found by any checker' }],
    }} />)
    expect(screen.getByText('Could not verify: Imaginary shunts')).toBeInTheDocument()
    expect(screen.getByText('Unverified')).toBeInTheDocument()
  })
})

describe('notes and merged deposits', () => {
  it('shows how a title was read, with the first reading', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Outcomes of imaginary shunts', status: 'verified', errors: [], warnings: [],
      reference_notes: [{ code: 'title_repaired_from_doi', text: 'Title read from the DOI record; the citation text contains it.', original_title: 'on demand', matched_title: 'Outcomes of imaginary shunts' }],
    }} />)
    expect(screen.getByText('Title read from the DOI record; the citation text contains it.')).toBeInTheDocument()
    expect(screen.getByText('First read as:')).toBeInTheDocument()
    expect(screen.getByText('on demand')).toBeInTheDocument()
    expect(screen.queryByText(/Suggestion/)).toBeNull()
  })

  it('links both works of a possible merge', () => {
    render(<ReferenceCard index={0} isCheckComplete reference={{
      title: 'Imaginary barriers', status: 'warning', errors: [],
      warnings: [{
        error_type: 'possible_deposit_merge', error_details: 'Possible merge of two references in the deposited list. Check the printed article.',
        doi_title: 'Outcomes of imaginary shunts', doi_url: 'https://doi.org/10.5555/example.1',
        title_match_title: 'Imaginary barriers', title_match_url: 'https://doi.org/10.5555/example.2',
      }],
    }} />)
    expect(screen.getByText(/Check the printed article/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /^Outcomes of imaginary shunts\s*\(opens in a new tab\)/ })).toHaveAttribute('href', 'https://doi.org/10.5555/example.1')
    expect(screen.getByRole('link', { name: /^Imaginary barriers\s*\(opens in a new tab\)/ })).toHaveAttribute('href', 'https://doi.org/10.5555/example.2')
  })
})

describe('counts and exports', () => {
  const verified = { title: 'A', status: 'verified', errors: [], warnings: [] }
  const references = [notPublic, notIndexed, verified]

  it('keeps both kinds under Unverified', () => {
    const stats = computeReferenceStats(references, true)
    expect(stats).toMatchObject({ withUnverified: 2, notPublic: 1, notIndexed: 1, verified: 1 })
    expect(applyStatusFilter(references, ['unverified'], true)).toHaveLength(2)
    expect(getEffectiveReferenceStatus(notPublic, false)).toBe('unverified')
    expect(getEffectiveReferenceStatus(notIndexed, false)).toBe('checking')
  })

  it('explains the chip', () => {
    expect(unverifiedChipTitle({ unverified: 3, notPublic: 1, notIndexed: 2 }))
      .toBe('3 references could not be verified. Of these, 1 is not a public work and 2 are works that indexes often do not hold.')
    expect(unverifiedChipTitle({ unverified: 1 })).toBe('1 reference could not be verified')
  })

  it('writes the same sentences to the reports', () => {
    const text = exportResultsAsPlainText({ stats: {}, references })
    expect(text).toContain('Imaginary shunts [NOT A PUBLIC WORK]')
    expect(text).toContain(NOT_PUBLIC)
    expect(text).toContain(`Could not verify: ${NOT_INDEXED}`)
    const markdown = exportResultsAsMarkdown({ stats: {}, references })
    expect(markdown).toContain('| Of which not public works | 1 |')
    expect(markdown).toContain(`**Could not verify:** ${NOT_INDEXED}`)
    expect(markdown).toContain(NOT_PUBLIC)
  })
})
