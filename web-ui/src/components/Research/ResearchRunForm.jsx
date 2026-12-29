import { useRef, useState } from 'react'
import Button from '../common/Button'
import { startResearchRun } from '../../utils/api'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { collectLlmRequestFields } from '../../utils/llmRequestFields'
import { apiError, countIdentifiers } from './format'
import { Checkbox, ErrorText, Field, FlagNote } from './ui'
import { DEFAULT_RESEARCH_OPTIONS, buildResearchFormData, inputClass } from './requests'

const PAPER_LIST_TYPES = ['.txt', '.csv', '.tsv']
const MAX_LIST_BYTES = 5 * 1024 * 1024

/**
 * Research export form: a paper list (paste or CSV/TXT upload) plus the same
 * options as `academic-refchecker --paper-list ... --research-export`.
 * Used from the batch-check form and from the Research panel.
 */
export default function ResearchRunForm({ initialIdentifiers = '', onStarted, disabled = false, submitLabel }) {
  const [identifiers, setIdentifiers] = useState(initialIdentifiers)
  const [file, setFile] = useState(null)
  const [label, setLabel] = useState('')
  const [options, setOptions] = useState(DEFAULT_RESEARCH_OPTIONS)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState(null)
  const fileInput = useRef(null)
  // Names from the core registry, so the form never offers a source the server lacks.
  const extraSources = useSettingsStore(state => state.settings?.extra_sources?.options)
  const extraSourceNames = (extraSources || []).map(source => source.name).join(', ')

  const set = (name) => (value) => setOptions((prev) => ({ ...prev, [name]: value }))
  const count = file ? null : countIdentifiers(identifiers)
  const canSubmit = !disabled && !submitting && (file || count > 0)

  const chooseFile = (event) => {
    const chosen = event.target.files?.[0]
    event.target.value = ''
    if (!chosen) return
    const lower = chosen.name.toLowerCase()
    if (!PAPER_LIST_TYPES.some((ext) => lower.endsWith(ext))) {
      setError('The paper list must be a .txt, .csv or .tsv file')
      return
    }
    if (chosen.size > MAX_LIST_BYTES) {
      setError('The paper list is larger than 5 MB')
      return
    }
    setError(null)
    setFile(chosen)
  }

  const submit = async () => {
    if (!canSubmit) return
    if (options.sample !== '' && !(Number(options.sample) > 0)) {
      setError('Sample size must be a positive number')
      return
    }
    if (options.s2Rps !== '' && !(Number(options.s2Rps) > 0)) {
      setError('Semantic Scholar requests per second must be greater than 0')
      return
    }
    if (options.s2MaxAttempts !== '' && !(Number.isInteger(Number(options.s2MaxAttempts)) && Number(options.s2MaxAttempts) >= 1)) {
      setError('Semantic Scholar attempts must be a whole number of at least 1')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const { fields } = collectLlmRequestFields()
      const formData = buildResearchFormData({ identifiers, file, label, options, llmFields: fields })
      const res = await startResearchRun(formData)
      // Credentials are per run: clear them once sent.
      setOptions((prev) => ({ ...prev, contactEmail: '', ncbiApiKey: '' }))
      onStarted?.(res.data)
    } catch (e) {
      setError(apiError(e, 'Could not start the research run'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div className="space-y-4" data-testid="research-run-form">
      <Field
        label="Paper list"
        htmlFor="research-identifiers"
        hint="One identifier or URL per line: arXiv IDs, DOIs, PMIDs, PMCIDs, OpenAlex IDs or PDF links. Or upload a CSV/TXT list (a CSV needs an identifier column such as id, doi, pmid or url; other columns can be used to stratify). A CSV with the columns citation, source and retrieved holds your own reference lists, one citation per row."
      >
        {file ? (
          <div
            className="rc-card flex items-center justify-between px-3 py-2 text-[13px]"
           
          >
            <span>{file.name}</span>
            <Button variant="ghost" size="sm" onClick={() => setFile(null)} disabled={submitting}>
              Remove
            </Button>
          </div>
        ) : (
          <textarea
            id="research-identifiers"
            value={identifiers}
            onChange={(e) => setIdentifiers(e.target.value)}
            rows={5}
            disabled={disabled || submitting}
            placeholder={'2401.12345\ndoi:10.5555/example.1\nPMID:12345678\nhttps://example.org/paper.pdf'}
            className="rc-textarea resize-y font-mono"
           
          />
        )}
        <div className="flex items-center gap-2 pt-1">
          <input
            ref={fileInput}
            type="file"
            accept={PAPER_LIST_TYPES.join(',')}
            className="hidden"
            onChange={chooseFile}
            data-testid="research-paper-list-input"
          />
          <Button variant="outline" size="sm" onClick={() => fileInput.current?.click()} disabled={disabled || submitting}>
            Upload CSV/TXT
          </Button>
          {!file && (
            <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
              {count} {count === 1 ? 'paper' : 'papers'}
            </span>
          )}
        </div>
      </Field>

      <Field label="Run name (optional)" htmlFor="research-label">
        <input id="research-label" className={inputClass} value={label}
          onChange={(e) => setLabel(e.target.value)} placeholder="e.g. NeurIPS 2024 sample" />
      </Field>

      <div className="grid gap-3 sm:grid-cols-2">
        <Checkbox id="research-no-llm" label="Deterministic mode (no LLM)" checked={options.noLlm}
          onChange={set('noLlm')}
          hint="Never calls an LLM or LLM web search; recorded in the manifest." />
        <div className="space-y-1">
          <Checkbox id="research-retry-failed" label="Retry failed papers" checked={options.retryFailed}
            onChange={set('retryFailed')} hint="On resume, re-run papers that failed or yielded no references." />
          <div className="pl-6">
            <Checkbox id="research-retry-transient" label="Only rate-limited or unreachable sources"
              checked={options.retryTransientOnly} onChange={set('retryTransientOnly')} disabled={!options.retryFailed}
              hint="Skip papers with no reference list; they would fail again." />
          </div>
        </div>
        <Checkbox id="research-retry-indeterminate" label="Retry indeterminate references"
          checked={options.retryIndeterminate} onChange={set('retryIndeterminate')}
          hint="On resume, re-check only the references a source could not answer for (failed in source_answers); other rows are kept." />
        <Checkbox id="research-progress-only" label="Show progress only" checked={options.progressOnly}
          onChange={set('progressOnly')}
          hint="For blinded studies: the app shows no counts of what was found. The files to download are complete." />
      </div>

      <Field label="Only where these sources failed (optional)" htmlFor="research-retry-sources"
        hint="With Retry indeterminate references: re-check only references where one of these sources failed, e.g. semantic_scholar or semantic_scholar,dblp.">
        <input id="research-retry-sources" className={inputClass}
          value={options.retrySources} disabled={!options.retryIndeterminate}
          onChange={(e) => set('retrySources')(e.target.value)} placeholder="semantic_scholar" />
      </Field>

      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Semantic Scholar requests per second (optional)" htmlFor="research-s2-rps"
          hint="Shared by all workers. Empty: 1 with an API key, 0.5 without.">
          <input id="research-s2-rps" type="number" min={0.01} step="any" className={inputClass}
            value={options.s2Rps} onChange={(e) => set('s2Rps')(e.target.value)} placeholder="1.0" />
        </Field>
        <Field label="Semantic Scholar attempts per request (optional)" htmlFor="research-s2-attempts"
          hint="Retries on rate limits, server errors and timeouts, honouring Retry-After. Empty: 6.">
          <input id="research-s2-attempts" type="number" min={1} className={inputClass}
            value={options.s2MaxAttempts} onChange={(e) => set('s2MaxAttempts')(e.target.value)} placeholder="6" />
        </Field>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Structured sources" htmlFor="research-structured"
          hint="For DOI/PMID/PMCID/OpenAlex inputs: jats, crossref, pubmed, openalex, all or none, tried in the order given. Default: jats,crossref.">
          <input id="research-structured" className={inputClass} value={options.structuredSources}
            onChange={(e) => set('structuredSources')(e.target.value)} placeholder="jats,crossref" />
        </Field>
        <Field label="Not-found minimum sources" htmlFor="research-min-sources"
          hint="0: any failed lookup makes an unmatched reference indeterminate. K: not found once K sources said no.">
          <input id="research-min-sources" type="number" min={0} className={inputClass}
            value={options.notFoundMinSources} onChange={(e) => set('notFoundMinSources')(e.target.value)} />
        </Field>
      </div>

      <Field label="Additional sources (optional)" htmlFor="research-extra-sources"
        hint={`Also ask these when looking for a reference${extraSourceNames ? `: ${extraSourceNames}` : ''}. Off by default; each adds requests and time. Their negative answers count toward K only when named below.`}>
        <input id="research-extra-sources" className={inputClass}
          value={options.extraSources} onChange={(e) => set('extraSources')(e.target.value)}
          placeholder={extraSourceNames.replaceAll(', ', ',')} />
      </Field>

      <Field label="Sources that count toward K (optional)" htmlFor="research-not-found-sources"
        hint="With K > 0: only negative answers from these sources count, e.g. crossref,openalex,semantic_scholar,pubmed. Other sources are still asked and listed in source_answers. DBLP, ACL Anthology and proceedings indexes hold little outside computer science.">
        <input id="research-not-found-sources" className={inputClass}
          value={options.notFoundSources} onChange={(e) => set('notFoundSources')(e.target.value)}
          placeholder="crossref,openalex,semantic_scholar,pubmed" />
      </Field>

      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="Sample N papers" htmlFor="research-sample" hint="Empty: check every paper.">
          <input id="research-sample" type="number" min={1} className={inputClass}
            value={options.sample} onChange={(e) => set('sample')(e.target.value)} placeholder="all" />
        </Field>
        <Field label="Stratify by column" htmlFor="research-stratify" hint="A CSV column, e.g. venue or year.">
          <input id="research-stratify" className={inputClass} value={options.stratifyBy}
            onChange={(e) => set('stratifyBy')(e.target.value)} placeholder="venue" />
        </Field>
        <Field label="Seed" htmlFor="research-seed">
          <input id="research-seed" type="number" className={inputClass}
            value={options.seed} onChange={(e) => set('seed')(e.target.value)} />
        </Field>
      </div>

      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Contact e-mail (optional)" htmlFor="research-email"
          hint="For the Crossref/OpenAlex polite pools and NCBI. Used for this run only, never stored.">
          <input id="research-email" type="email" autoComplete="off" className={inputClass}
            value={options.contactEmail} onChange={(e) => set('contactEmail')(e.target.value)} />
        </Field>
        <Field label="NCBI API key (optional)" htmlFor="research-ncbi"
          hint="For PubMed/PMC inputs. Used for this run only, never stored.">
          <input id="research-ncbi" type="password" autoComplete="off" className={inputClass}
            value={options.ncbiApiKey} onChange={(e) => set('ncbiApiKey')(e.target.value)} />
        </Field>
      </div>

      <FlagNote />
      <ErrorText>{error}</ErrorText>

      <Button onClick={submit} loading={submitting} disabled={!canSubmit}>
        {submitLabel || (file ? 'Start research export' : `Start research export (${count} ${count === 1 ? 'paper' : 'papers'})`)}
      </Button>
    </div>
  )
}
