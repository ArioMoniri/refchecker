import { describe, expect, it } from 'vitest'
import { DEFAULT_RESEARCH_OPTIONS, buildBenchmarkPayload, buildResearchFormData, retryFailedValue } from './requests'
import { countIdentifiers, formatInterval, formatPercent } from './format'

const llmFields = {
  use_llm: true,
  llm_config_id: 3,
  llm_provider: 'anthropic',
  llm_model: 'model-x',
  api_key: 'user-key',
  hallucination_config_id: 3,
  hallucination_provider: 'anthropic',
  hallucination_model: 'model-x',
  hallucination_api_key: 'user-key',
  semantic_scholar_api_key: 's2-key',
}

const entries = (formData) => Object.fromEntries(Array.from(formData.entries()))

describe('buildResearchFormData', () => {
  it('sends the CLI options under their flag names', () => {
    const body = entries(buildResearchFormData({
      identifiers: '2401.12345\ndoi:10.1/x',
      label: ' Pilot ',
      options: {
        ...DEFAULT_RESEARCH_OPTIONS,
        structuredSources: 'jats,crossref',
        notFoundMinSources: '2',
        notFoundSources: ' crossref,openalex,pubmed ',
        retryFailed: true,
        retryIndeterminate: true,
        retrySources: ' semantic_scholar,dblp ',
        s2Rps: '0.5',
        s2MaxAttempts: '8',
        sample: '10',
        stratifyBy: 'venue',
        seed: '7',
        contactEmail: 'me@example.org',
        ncbiApiKey: 'ncbi-secret',
      },
      llmFields,
    }))
    expect(body).toMatchObject({
      identifiers: '2401.12345\ndoi:10.1/x',
      label: 'Pilot',
      no_llm: 'false',
      structured_sources: 'jats,crossref',
      not_found_min_sources: '2',
      not_found_sources: 'crossref,openalex,pubmed',
      retry_failed: 'true',
      retry_indeterminate: 'true',
      retry_sources: 'semantic_scholar,dblp',
      s2_rps: '0.5',
      s2_max_attempts: '8',
      sample: '10',
      sample_stratify_by: 'venue',
      seed: '7',
      contact_email: 'me@example.org',
      ncbi_api_key: 'ncbi-secret',
      llm_provider: 'anthropic',
      api_key: 'user-key',
      semantic_scholar_api_key: 's2-key',
    })
  })

  it('sends no LLM settings or keys in deterministic mode', () => {
    const body = entries(buildResearchFormData({
      identifiers: '2401.12345',
      options: { ...DEFAULT_RESEARCH_OPTIONS, noLlm: true },
      llmFields,
    }))
    expect(body.no_llm).toBe('true')
    expect(body.use_llm).toBe('false')
    expect(body).not.toHaveProperty('api_key')
    expect(body).not.toHaveProperty('llm_provider')
    expect(body).not.toHaveProperty('hallucination_api_key')
    expect(body).not.toHaveProperty('sample')
    expect(body).not.toHaveProperty('contact_email')
    // Empty Semantic Scholar settings are left to the server defaults.
    expect(body).not.toHaveProperty('s2_rps')
    expect(body).not.toHaveProperty('s2_max_attempts')
    expect(body.retry_indeterminate).toBe('false')
    expect(body).not.toHaveProperty('retry_sources')
  })

  it('sends retry sources only with retry indeterminate references', () => {
    const off = entries(buildResearchFormData({
      identifiers: '2401.12345',
      options: { ...DEFAULT_RESEARCH_OPTIONS, retrySources: 'semantic_scholar' },
    }))
    expect(off).not.toHaveProperty('retry_sources')
  })

  it('uploads a file instead of pasted identifiers', () => {
    const file = new File(['id\n2401.12345\n'], 'list.csv', { type: 'text/csv' })
    const formData = buildResearchFormData({ identifiers: 'ignored', file, options: DEFAULT_RESEARCH_OPTIONS })
    expect(formData.get('paper_list')).toBeInstanceOf(File)
    expect(formData.has('identifiers')).toBe(false)
  })
})

describe('buildBenchmarkPayload', () => {
  const inspection = { label_column: 'label', columns: ['label', 'text', 'type'] }
  const settings = {
    labelColumn: 'label',
    textColumn: 'text',
    groupColumn: 'type',
    fabricated: ['HALLUCINATED'],
    fabricatedText: '',
    sample: '50',
    seed: '3',
    maxFailedSources: '1',
    noLlm: false,
  }

  it('maps the settings to the --benchmark-* options', () => {
    expect(buildBenchmarkPayload(settings, inspection, llmFields)).toMatchObject({
      label_column: 'label',
      text_column: 'text',
      group_column: 'type',
      fabricated_values: ['HALLUCINATED'],
      sample: 50,
      seed: 3,
      max_failed_sources: 1,
      no_llm: false,
      api_key: 'user-key',
    })
  })

  it('reads typed values when another label column is chosen', () => {
    const payload = buildBenchmarkPayload(
      { ...settings, labelColumn: 'type', fabricatedText: 'fake, made_up ,' },
      inspection,
      null,
    )
    expect(payload.fabricated_values).toEqual(['fake', 'made_up'])
  })

  it('leaves out keys and sample in deterministic mode', () => {
    const payload = buildBenchmarkPayload({ ...settings, sample: '', noLlm: true }, inspection, llmFields)
    expect(payload).toMatchObject({ no_llm: true, use_llm: false, semantic_scholar_api_key: 's2-key' })
    expect(payload).not.toHaveProperty('api_key')
    expect(payload).not.toHaveProperty('sample')
  })
})

describe('format helpers', () => {
  it('formats proportions and intervals', () => {
    expect(formatPercent(0.1234)).toBe('12.3%')
    expect(formatPercent(null)).toBe('—')
    expect(formatInterval(0.05, 0.2)).toBe('5.0–20.0%')
    expect(countIdentifiers('a\n\n# comment\n b \n')).toBe(2)
  })
})

describe('retryFailedValue', () => {
  it('maps the two checkboxes to --retry-failed [all|transient]', () => {
    expect(retryFailedValue(false, true)).toBe(false)
    expect(retryFailedValue(true, false)).toBe(true)
    expect(retryFailedValue(true, true)).toBe('transient')
  })
})
