// Display rules of the citation check. Verdicts, reasons and their wording come
// from the API (refchecker.claims.labels); nothing is decided here.

import { scrollBehavior as systemScrollBehavior } from '../../utils/motion'

export const VERDICTS = ['supported', 'partly_supported', 'contradicted', 'inconclusive', 'not_checked']
export const TIERS = ['consistent', 'minor', 'major', 'could_not_check']

/** Icon and mark used for a tier: the same shapes as the verdicts. */
export const TIER_SHAPE = {
  consistent: 'supported',
  minor: 'partly_supported',
  major: 'contradicted',
  could_not_check: 'not_checked',
}

export const SHORT_LABELS = {
  supported: 'Supported',
  partly_supported: 'Partly supported',
  contradicted: 'Contradicted',
  inconclusive: 'Inconclusive',
  not_checked: 'Not checked',
  waiting: 'Waiting',
}

// A sentence with several results shows the one that most needs reading first.
const URGENCY = ['contradicted', 'partly_supported', 'inconclusive', 'not_checked', 'waiting', 'supported']

export const verdictOf = (claim) => claim?.verdict || 'waiting'

export const EMPTY_FILTERS = { verdicts: [], bases: [], review: 'all', refId: null }

export const hasFilters = (filters) =>
  filters.verdicts.length > 0 || filters.bases.length > 0 || filters.review !== 'all' || Boolean(filters.refId)

export const isReviewed = (reviews, claimId) => reviews?.[claimId]?.current === true

export function filterClaims(claims, filters, reviews) {
  return (claims || []).filter((claim) => {
    if (filters.verdicts.length && !filters.verdicts.includes(verdictOf(claim))) return false
    if (filters.bases.length && !filters.bases.includes(claim.source?.kind || 'none')) return false
    if (filters.refId && claim.ref_id !== filters.refId) return false
    if (filters.review === 'open' && isReviewed(reviews, claim.id)) return false
    if (filters.review === 'done' && !isReviewed(reviews, claim.id)) return false
    return true
  })
}

/** Claims grouped by the sentence they come from, in document order. */
export function groupBySentence(claims, sentences) {
  const byId = new Map((sentences || []).map((sentence) => [sentence.id, sentence]))
  const groups = []
  for (const claim of claims) {
    const last = groups[groups.length - 1]
    if (last && last.sentenceId === claim.sentence_id) last.claims.push(claim)
    else groups.push({ sentenceId: claim.sentence_id, sentence: byId.get(claim.sentence_id), claims: [claim] })
  }
  return groups
}

/** One mark per located sentence: its rectangles and every verdict in it. */
export function sentenceMarks(run, visibleIds) {
  const claims = new Map()
  for (const claim of run?.claims || []) {
    if (!claims.has(claim.sentence_id)) claims.set(claim.sentence_id, [])
    claims.get(claim.sentence_id).push(claim)
  }
  return (run?.sentences || []).flatMap((sentence) => {
    const own = claims.get(sentence.id) || []
    if (!own.length || !sentence.rects?.length) return []
    const counts = {}
    for (const claim of own) counts[verdictOf(claim)] = (counts[verdictOf(claim)] || 0) + 1
    const verdicts = URGENCY.filter((verdict) => counts[verdict])
    return [{
      id: sentence.id,
      page: sentence.rects[0].page,
      rects: sentence.rects,
      counts,
      verdicts,
      lead: verdicts[0],
      dimmed: visibleIds ? !own.some((claim) => visibleIds.has(claim.id)) : false,
      firstClaimId: (visibleIds && own.find((claim) => visibleIds.has(claim.id))?.id) || own[0].id,
      name: `Page ${sentence.rects[0].page}, ${own.length} ${own.length === 1 ? 'claim' : 'claims'}: `
        + verdicts.map((verdict) => `${counts[verdict]} ${SHORT_LABELS[verdict].toLowerCase()}`).join(', '),
    }]
  })
}

export const BADGE_SIZE = 24
const BADGE_GAP = 2

/**
 * Margin position of each mark on a page: on the side of its column, at the
 * first line of the sentence, moved down when another badge is already there.
 */
export function placeBadges(marks, height) {
  const last = { left: -Infinity, right: -Infinity }
  return marks
    .map((mark) => ({ mark, rect: mark.rects.find((rect) => rect.page === mark.page) }))
    .sort((a, b) => a.rect.y0 - b.rect.y0 || a.rect.x0 - b.rect.x0)
    .map(({ mark, rect }) => {
      // The left edge of the whole sentence tells its column.
      const edge = Math.min(...mark.rects.filter((item) => item.page === mark.page).map((item) => item.x0))
      const side = edge > 0.48 ? 'right' : 'left'
      const middle = ((rect.y0 + rect.y1) / 2) * height - BADGE_SIZE / 2
      const top = Math.min(Math.max(middle, last[side] + BADGE_SIZE + BADGE_GAP), Math.max(0, height - BADGE_SIZE))
      last[side] = top
      return { mark, side, top }
    })
}

export function countsLine(run) {
  const counts = run?.counts || {}
  const total = counts.claims || 0
  const parts = VERDICTS.map((verdict) => `${counts[verdict] || 0} ${SHORT_LABELS[verdict].toLowerCase()}`)
  if (counts.pending) parts.push(`${counts.pending} waiting`)
  if (counts.unresolved) parts.push(`${counts.unresolved} ${counts.unresolved === 1 ? 'citation' : 'citations'} not matched`)
  return `${counts.total_is_lower_bound ? 'At least ' : ''}${total} ${total === 1 ? 'claim' : 'claims'}: ${parts.join(', ')}`
}

/** Citations the reader leaves out on purpose. */
export function notCovered(run) {
  const tables = run?.document?.citations_in_tables || 0
  const after = run?.document?.citations_after_reference_list || 0
  if (!tables && !after) return null
  const parts = []
  if (tables) parts.push(`${tables} in tables or captions`)
  if (after) parts.push(`${after} after the reference list`)
  return `Citations not covered: ${parts.join(', ')}.`
}

/** What the header says about how much was done. */
export function runMessage(run) {
  if (!run) return 'Splitting sentences into claims'
  const checked = run.counts?.checked || 0
  const total = run.counts?.claims || 0
  const least = run.counts?.total_is_lower_bound ? 'at least ' : ''
  const stop = run.stop_reason
  const done = `${checked} of ${least}${total} claims have a result.`
  switch (run.state) {
    case 'running':
      if (run.updating) return 'Updating the results'
      return total ? `Checked ${total - (run.counts?.pending || 0)} of ${total}` : 'Splitting sentences into claims'
    case 'cancelled':
      return `Stopped. ${done}`
    case 'interrupted':
      return `RefChecker closed before this check finished. ${done}`
    case 'failed':
      return `The check stopped. ${stop?.message || ''} ${done} Results so far are saved.`.replace(/\s+/g, ' ')
    case 'partial':
      if (stop?.code === 'limit') return `Stopped at the limit you set on ${{ calls: 'model calls', tokens: 'tokens', cost: 'cost' }[stop.limit] || 'this run'}. ${done}`
      if (run.counts?.reasons?.over_limit) return `Stopped at your limit of ${run.limits.max_claims} ${run.limits.max_claims === 1 ? 'claim' : 'claims'}. ${done}`
      return `${stop?.message ? `${stop.message} ` : ''}${done}`
    case 'abstained':
      return run.style?.reason_text || 'No claims were checked.'
    default:
      return `Checked ${checked} of ${least}${total} claims.`
  }
}

const CHANGED_UPLOAD = {
  removed: 'Based on a file you removed',
  replaced: 'Based on a file you replaced',
  added: 'Does not use the file you added yet',
}

/** What to say about a result whose uploaded file changed after the run read it. */
export const changedUploadText = (claim, changed) => (claim.source ? CHANGED_UPLOAD[changed?.[claim.ref_id]] : null) || null

/** The finding without repeating values its text already names. */
export function issueText(issue) {
  const text = issue.detail || issue.field
  const names = (value) => text.toLowerCase().includes(String(value).trim().toLowerCase())
  const compares = /\bcited\b/i.test(text) && /\b(?:actual|found)\b/i.test(text)
  return issue.cited && issue.found && !compares && !(names(issue.cited) && names(issue.found)) ? { text, values: `Cited: ${issue.cited}. Found: ${issue.found}.` } : { text, values: null }
}

export function formatTokens(value) {
  if (value === null || value === undefined) return 'unknown'
  return value < 1000 ? String(value) : `${(value / 1000).toFixed(value < 10000 ? 1 : 0)}K`
}

export function usageLine(usage) {
  if (!usage?.calls) return null
  const tokens = usage.input_tokens === null || usage.input_tokens === undefined
    ? 'tokens unknown'
    : `${formatTokens(usage.input_tokens + usage.output_tokens)} tokens`
  const cost = usage.cost_usd === null || usage.cost_usd === undefined ? 'cost unknown' : `about $${usage.cost_usd.toFixed(usage.cost_usd < 1 ? 3 : 2)}`
  return `${usage.calls} model ${usage.calls === 1 ? 'call' : 'calls'}, ${tokens}, ${cost}`
}

export const errorText = (error, fallback) => {
  const detail = error?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : fallback
}

export function readPreference(key, fallback) {
  try {
    const value = window.localStorage.getItem(`citation-check:${key}`)
    return value === null || value === undefined ? fallback : JSON.parse(value)
  } catch {
    return fallback
  }
}

export function savePreference(key, value) {
  try {
    window.localStorage.setItem(`citation-check:${key}`, JSON.stringify(value))
  } catch {
    /* private window: the preference lasts for this visit */
  }
}

/**
 * A short scroll shows which way the selection moved. A long one is only a blur of pages, so it jumps.
 * People who asked for less motion always get the jump.
 */
export function scrollBehavior(element, scroller) {
  if (!element || !scroller) return systemScrollBehavior()
  const distance = Math.abs(element.getBoundingClientRect().top - scroller.getBoundingClientRect().top)
  return distance > 2 * scroller.clientHeight ? 'auto' : systemScrollBehavior()
}
