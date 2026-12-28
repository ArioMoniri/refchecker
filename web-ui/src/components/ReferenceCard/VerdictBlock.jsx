import { useEffect, useRef, useState } from 'react'
import StatusMark from '../common/StatusMark'
import { LabelledRow } from './ReferenceNotes'
import { VERDICTS } from '../../utils/verdicts'

const urlPattern = /https?:\/\/[^\s]+/g

/** Text with its URLs clickable and everything else untouched. */
function LinkedText({ text: value }) {
  const text = asText(value)
  if (!text) return null
  const parts = []
  let last = 0
  for (const match of text.matchAll(urlPattern)) {
    if (match.index > last) parts.push(text.slice(last, match.index))
    parts.push({ url: match[0] })
    last = match.index + match[0].length
  }
  if (last < text.length) parts.push(text.slice(last))
  return parts.map((part, i) => (typeof part === 'string'
    ? <span key={i}>{part}</span>
    : (
      <a key={i} href={part.url} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: 'anywhere' }}>{part.url}</a>
    )))
}

// Parse error_details to extract cited/actual values.
// Handles the three-line format: "Title mismatch:\n  cited:  value\n  actual: value"
function parseErrorDetails(details) {
  if (!details) return null
  const lines = details.split('\n')
  if (lines.length >= 3) {
    return {
      prefix: lines[0].replace(/:$/, '').trim(),
      cited: lines[1].match(/cited:\s*(.*)/)?.[1].trim() ?? null,
      actual: lines[2].match(/actual:\s*(.*)/)?.[1].trim() ?? null,
      rest: lines.slice(3).map(line => line.trim()).filter(Boolean).join(' '),
    }
  }
  // Legacy one-line format: "prefix cited: 'value' actual: 'value'"
  const at = details.indexOf('cited:')
  return {
    prefix: at > 0 ? details.substring(0, at).trim() : at === 0 ? null : details,
    cited: details.match(/cited:\s*'([^']*)'/)?.[1] ?? null,
    actual: details.match(/actual:\s*'([^']*)'/)?.[1] ?? null,
  }
}

/** Any stored value as text: older results hold numbers or objects here. */
function asText(value) {
  if (value == null || typeof value === 'string') return value
  if (typeof value !== 'object') return String(value)
  if (Array.isArray(value)) return value.map(asText).join(', ')
  try { return JSON.stringify(value) } catch { return String(value) }
}

const FIELD_NAMES = { author: 'Author', year: 'Year', venue: 'Venue', title: 'Title' }
const fieldName = (type) => FIELD_NAMES[type] || type?.charAt(0).toUpperCase() + type?.slice(1) || 'Unknown'

/** One issue as {text, cited, actual}, whichever of the two field-name conventions it uses. */
function readIssue(issue) {
  // Warnings reach us as the verifier's native {error_type, error_details} or
  // the recheck/core variant {warning_type, warning_details}. Reading only one
  // rendered the other as a meaningless "Unknown mismatch".
  const type = asText(issue?.error_type || issue?.warning_type)
  const details = asText(issue?.error_details || issue?.warning_details)
  const parsed = parseErrorDetails(details)
  let base = ((parsed?.cited || parsed?.actual) && typeof parsed.prefix === 'string')
    ? parsed.prefix.replace(/:$/, '')
    : (details || (type ? `${fieldName(type)} mismatch` : 'Mismatch'))
  // A note after the two values belongs to the message.
  if (parsed?.rest && base !== details) base = `${base}. ${parsed.rest}`
  // e.g. "title (v3 vs v1 update)" keeps "(v3 vs v1 update)"
  const version = type?.match(/\(v\d+\s+vs\s+v\d+\s+update\)/i)?.[0]
  return {
    text: version && base && !base.includes(version) ? `${base} ${version}` : (base || ''),
    cited: parsed?.cited || asText(issue?.cited_value),
    actual: parsed?.actual || asText(issue?.actual_value),
  }
}

const COLLAPSE_LINES = 3

/** A cited or found value. Very long ones fold to three lines, with a button to open them. */
function Value({ text }) {
  const [expanded, setExpanded] = useState(false)
  const [long, setLong] = useState(false)
  const ref = useRef(null)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const line = parseFloat(getComputedStyle(el).lineHeight) || 20
    setLong(el.scrollHeight > line * COLLAPSE_LINES + 2)
  }, [text])
  return (
    <>
      <span ref={ref} className={long && !expanded ? 'rc-value rc-value-folded' : 'rc-value'}>
        <LinkedText text={String(text)} />
      </span>
      {long && (
        <button type="button" className="rc-text-btn" aria-expanded={expanded} onClick={() => setExpanded(v => !v)}>
          {expanded ? 'Show less' : 'Show all'}
        </button>
      )}
    </>
  )
}

function Issue({ status, children, cited, actual }) {
  const verdict = VERDICTS[status]
  return (
    <div className="rc-issue">
      <StatusMark status={status} size={14} decorative style={{ marginTop: 3 }} />
      <div className="min-w-0 flex-1">
        <div>
          <span style={{ color: verdict.color, fontWeight: 500 }}>{verdict.label}:</span>{' '}
          {children}
        </div>
        {(cited || actual) && (
          <dl className="rc-compare">
            {cited && <div><dt>Cited</dt><dd><Value text={cited} /></dd></div>}
            {actual && <div><dt>Found</dt><dd><Value text={actual} /></dd></div>}
          </dl>
        )}
      </div>
    </div>
  )
}

/**
 * Why a reference has the verdict it has. Always fully visible: a reader must
 * not have to open anything to see a problem or its reason.
 */
export default function VerdictBlock({
  title,
  assessment,          // the hallucination assessment, only when it stands
  unverifiedReason,    // string when the reference could not be verified
  errors = [],
  warnings = [],
  suggestions = [],
  hiddenByStyle = [],  // differences the citation style allows: shown, not counted
  styleName,
  kind, kindReason,    // why no source holds it, or none was searched (core/not_found_kind.py)
  lookupFailed = false, // no answer came, so nothing is known about the reference
  onOpenLink,
  pendingNote,         // progress of the hallucination check
}) {
  if (!assessment && unverifiedReason == null && !errors.length && !warnings.length && !suggestions.length && !hiddenByStyle.length && !pendingNote) return null
  return (
    <div className="rc-verdict-block">
      {assessment && (
        <div className="rc-issue">
          <StatusMark status="hallucination" size={14} decorative style={{ marginTop: 3 }} />
          <div className="min-w-0 flex-1">
            <div style={{ color: 'var(--color-hallucination)', fontWeight: 500 }}>Likely hallucinated</div>
            {assessment.explanation && <div>{asText(assessment.explanation)}</div>}
            {assessment.link && (
              <a href={assessment.link} target="_blank" rel="noopener noreferrer" style={{ overflowWrap: 'anywhere' }}>{assessment.link}</a>
            )}
            <div className="rc-hint">Search for the title yourself before you remove it.</div>
          </div>
        </div>
      )}
      {errors.map((error, i) => {
        const { text, cited, actual } = readIssue(error)
        return <Issue key={`e${i}`} status="error" cited={cited} actual={actual}><LinkedText text={text} /></Issue>
      })}
      {warnings.map((warning, i) => {
        if ((warning.error_type || warning.warning_type) === 'possible_deposit_merge') {
          return (
            <Issue key={`w${i}`} status="warning">
              {warning.error_details || warning.warning_details}
              <LabelledRow label="DOI record:" url={warning.doi_url} onOpen={onOpenLink}>{warning.doi_title}</LabelledRow>
              <LabelledRow label="Title match:" url={warning.title_match_url} onOpen={onOpenLink}>{warning.title_match_title}</LabelledRow>
            </Issue>
          )
        }
        const { text, cited, actual } = readIssue(warning)
        return <Issue key={`w${i}`} status="warning" cited={cited} actual={actual}><LinkedText text={text} /></Issue>
      })}
      {suggestions.map((suggestion, i) => (
        <Issue key={`s${i}`} status="suggestion">
          <LinkedText text={suggestion.suggestion_details || suggestion.message || (typeof suggestion === 'string' ? suggestion : '')} />
        </Issue>
      ))}
      {unverifiedReason != null && (
        <div className="rc-issue">
          <StatusMark status="unverified" size={14} decorative style={{ marginTop: 3 }} />
          <div className="min-w-0 flex-1">
            {kind && kindReason ? (
              <>
                <div>{kindReason}</div>
                {kind === 'not_indexed_expected' && <div>Sources: <LinkedText text={unverifiedReason} /></div>}
              </>
            ) : lookupFailed ? (
              <>
                <div>Could not check: a source did not answer. Check the reference again later.</div>
                <div className="rc-hint"><LinkedText text={unverifiedReason} /></div>
              </>
            ) : (
              <>
                <div>Could not verify: {title || 'Unknown'}</div>
                <div className="rc-hint">Subreason: <LinkedText text={unverifiedReason} /></div>
              </>
            )}
            {/checker failures:|All available checkers failed/.test(unverifiedReason || '') && (
              <div>Some sources did not answer, so this result is incomplete. Check the reference again later.</div>
            )}
          </div>
        </div>
      )}
      {hiddenByStyle.map((issue, i) => {
        const { text, cited, actual } = readIssue(issue)
        return (
          <div key={`h${i}`} className="rc-hint" data-hidden-issue>
            Not counted in {styleName || 'this citation style'}: <LinkedText text={text} />
            {(cited || actual) && <>. {cited && <>Cited “{cited}”</>}{cited && actual && ', '}{actual && <>found “{actual}”</>}</>}
          </div>
        )
      })}
      {pendingNote && <div className="rc-hint">{pendingNote}</div>}
    </div>
  )
}
