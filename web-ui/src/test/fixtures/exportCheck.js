/** One synthetic finished check with every verdict, for the export comparison. */
export const EXPORT_NOW = '2026-01-15T12:00:00Z'

export const EXPORT_CHECK = {
  paperTitle: 'Example manuscript on synthetic studies',
  paperSource: 'refs.bib',
  stats: {
    total_refs: 6, processed_refs: 6, errors_count: 1, warnings_count: 2, suggestions_count: 1,
    unverified_count: 2, hallucination_count: 1, refs_with_errors: 1, refs_with_warnings_only: 1, refs_verified: 2, verified_count: 2,
  },
  references: [
    {
      index: 0, title: 'A verified example study', authors: ['Jane Roe', 'John Doe'], year: 2021, venue: 'J Example Stud',
      doi: '10.5555/example.1', status: 'verified', errors: [], warnings: [], suggestions: [],
      verified_url: 'https://doi.org/10.5555/example.1', matched_database: 'Crossref',
      authoritative_urls: [{ type: 'doi', url: 'https://doi.org/10.5555/example.1' }],
    },
    {
      index: 1, title: 'Wrong year, right study', authors: ['Jane Roe'], year: 2016, venue: 'J Example Stud',
      doi: '10.5555/example.2', status: 'warning', errors: [], suggestions: [],
      warnings: [{ error_type: 'year', error_details: 'Year mismatch:\n       cited:  2016\n       actual: 2015', cited_value: '2016', actual_value: '2015', ref_year_correct: 2015 }],
      authoritative_urls: [{ type: 'doi', url: 'https://doi.org/10.5555/example.2' }],
    },
    {
      index: 2, title: 'Another author entirely', authors: ['Pat Poe', 'John Doe'], year: 2019, venue: 'Example Proceedings', status: 'error',
      errors: [{ error_type: 'author', error_details: 'Author 1 mismatch:\n       cited:  Pat Poe\n       actual: Jane Roe', ref_authors_correct: 'Jane Roe, John Doe' }],
      warnings: [{ error_type: 'venue', error_details: "Venue mismatch: cited: 'Example Proceedings' actual: 'Proceedings of the Example Conference'", ref_venue_correct: 'Proceedings of the Example Conference' }],
      suggestions: [], cited_url: 'https://example.org/paper.pdf',
    },
    {
      index: 3, title: 'Nobody could find this one', authors: ['Sam Noe'], year: 2020, venue: 'J Example Stud', status: 'unverified',
      errors: [{ error_type: 'unverified', error_details: 'Paper not found by any checker' }], warnings: [], suggestions: [],
    },
    {
      index: 4, title: 'A study that may not exist, with "quotes" & commas', authors: ['Al Goe', 'et al.'], year: 2023, venue: 'Annals of Examples', status: 'hallucination',
      errors: [{ error_type: 'unverified', error_details: 'Paper not found by any checker' }], warnings: [], suggestions: [],
      hallucination_assessment: { verdict: 'LIKELY', explanation: 'No record of this title was found.', link: 'https://example.org/search' },
    },
    {
      index: 5, title: 'Could include a link', authors: ['Jo Moe'], year: 2022, venue: 'arXiv', arxiv_id: '2201.00001', status: 'suggestion', errors: [], warnings: [],
      suggestions: [{ suggestion_type: 'url', suggestion_details: 'Reference could include arXiv URL: https://arxiv.org/abs/2201.00001' }],
    },
  ],
}

/** Every file the Export menu can write, as {name: text}. `f` is utils/formatters.js. */
export function exportEverything(f) {
  const out = {}
  const formats = {
    markdown: f.exportResultsAsMarkdown, text: f.exportResultsAsPlainText, bibtex: f.exportResultsAsBibtex,
    ris: f.exportResultsAsRIS, jsonl: f.exportResultsAsJsonl, csv: f.exportResultsAsCsv,
  }
  const modes = {
    original: EXPORT_CHECK.references.map(f.asCitedReference),
    corrected: EXPORT_CHECK.references.map(f.applyReferenceCorrections),
  }
  for (const [mode, references] of Object.entries(modes)) {
    for (const [name, write] of Object.entries(formats)) out[`${mode}.${name}`] = write({ ...EXPORT_CHECK, references })
  }
  for (const name of Object.keys(formats)) out[`corrections-only.${name}`] = f.exportCorrectionsOnly(EXPORT_CHECK.references, name)
  out['diff.markdown'] = f.exportDiffAsMarkdown(EXPORT_CHECK)
  out['diff.csv'] = f.exportDiffAsCsv(EXPORT_CHECK)
  for (const { id } of f.CITATION_STYLES) out[`style.${id}`] = EXPORT_CHECK.references.map((r, i) => f.exportReferenceAsStyle(r, id, i)).join('\n')
  out['zotero.json'] = JSON.stringify(f.referencesToZoteroItems(modes.corrected), null, 2)
  return out
}
