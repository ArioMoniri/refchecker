import { appendFields, compactFields } from '../../utils/llmRequestFields'

// Request bodies for the research and benchmark endpoints. Option names match
// the CLI flags so a run means the same thing whichever path started it.

export const inputStyle = {
  backgroundColor: 'var(--color-bg-primary)',
  color: 'var(--color-text-primary)',
  border: '1px solid var(--color-border)',
}

export const inputClass = 'w-full px-3 py-2 text-sm rounded-lg focus:outline-none focus:ring-2'

export const DEFAULT_RESEARCH_OPTIONS = {
  noLlm: false,
  structuredSources: '',
  extraSources: '',
  notFoundMinSources: 0,
  notFoundSources: '',
  sample: '',
  stratifyBy: '',
  seed: 0,
  retryFailed: false,
  retryTransientOnly: false,
  retryIndeterminate: false,
  retrySources: '',
  s2Rps: '',
  s2MaxAttempts: '',
  contactEmail: '',
  ncbiApiKey: '',
}

/**
 * retry_failed form value, as the CLI's --retry-failed [all|transient]:
 * false (off), true (all; the server reads it as 'all'), or 'transient'
 * (only rate_limited / source_unavailable failures).
 */
export function retryFailedValue(retryFailed, transientOnly) {
  if (!retryFailed) return false
  return transientOnly ? 'transient' : true
}

function optionalNumber(value) {
  if (value === '' || value === null || value === undefined) return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

/**
 * Multipart body for POST /api/research/runs (--no-llm, --structured-sources, --extra-sources,
 * --not-found-min-sources, --not-found-sources, --retry-failed, --retry-indeterminate, --retry-sources,
 * --s2-rps, --s2-max-attempts, --sample, --sample-stratify-by, --seed, --contact-email,
 * --ncbi-api-key). The contact e-mail and NCBI key are sent for this run only; the
 * server never stores or returns them.
 */
export function buildResearchFormData({ identifiers, file, label, options, llmFields }) {
  const formData = new FormData()
  if (file) formData.append('paper_list', file)
  else formData.append('identifiers', identifiers)
  appendFields(formData, {
    label: label?.trim() || null,
    no_llm: options.noLlm,
    structured_sources: options.structuredSources?.trim() || null,
    extra_sources: options.extraSources?.trim() || null,
    not_found_min_sources: Number(options.notFoundMinSources) || 0,
    not_found_sources: options.notFoundSources?.trim() || null,
    retry_failed: retryFailedValue(options.retryFailed, options.retryTransientOnly),
    retry_indeterminate: options.retryIndeterminate,
    retry_sources: options.retryIndeterminate ? options.retrySources?.trim() || null : null,
    s2_rps: optionalNumber(options.s2Rps),
    s2_max_attempts: optionalNumber(options.s2MaxAttempts),
    sample: options.sample === '' || options.sample === null ? null : Number(options.sample),
    sample_stratify_by: options.stratifyBy?.trim() || null,
    seed: Number(options.seed) || 0,
    contact_email: options.contactEmail?.trim() || null,
    ncbi_api_key: options.ncbiApiKey?.trim() || null,
  })
  if (options.noLlm) {
    // Deterministic mode: no LLM settings or keys leave the browser.
    appendFields(formData, { use_llm: false, semantic_scholar_api_key: llmFields?.semantic_scholar_api_key })
  } else if (llmFields) {
    appendFields(formData, llmFields)
  }
  return formData
}

/** JSON body for POST /api/benchmark/runs/{id}/start (--benchmark-* flags). */
export function buildBenchmarkPayload(settings, inspection, llmFields) {
  const usesDetectedLabel = settings.labelColumn === (inspection?.label_column || '')
  const fabricated = usesDetectedLabel
    ? settings.fabricated
    : settings.fabricatedText.split(',').map((value) => value.trim()).filter(Boolean)
  const payload = {
    label_column: settings.labelColumn || null,
    text_column: settings.textColumn || null,
    group_column: settings.groupColumn || null,
    fabricated_values: fabricated.length ? fabricated : null,
    sample: settings.sample === '' || settings.sample === null ? null : Number(settings.sample),
    seed: Number(settings.seed) || 0,
    max_failed_sources: Number(settings.maxFailedSources) || 0,
    no_llm: !!settings.noLlm,
  }
  if (settings.noLlm) {
    return compactFields({ ...payload, use_llm: false, semantic_scholar_api_key: llmFields?.semantic_scholar_api_key })
  }
  return compactFields({ ...payload, ...(llmFields || {}) })
}
