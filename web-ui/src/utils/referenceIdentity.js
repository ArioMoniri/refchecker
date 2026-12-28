/**
 * Which stored reference a row on screen stands for.
 *
 * The server numbers references from 1 and keeps those numbers when one is
 * removed (1, 2, 4, 5). The screen numbers rows from 0 by position. Sending a
 * row number where the server expects its own acts on a different reference, so
 * every request goes through `refRequestId`.
 */

const isSet = (value) => value !== null && value !== undefined && value !== ''

// Stored results can come from older versions; an empty entry in a list of
// issues, or something that is not a list, cannot be shown and would stop the
// page. The reference keeps its stored status.
const withoutUnreadableIssues = (ref) => {
  const clean = {}
  for (const field of ['errors', 'warnings', 'suggestions']) {
    if (isSet(ref[field]) && !Array.isArray(ref[field])) clean[field] = []
    else if (Array.isArray(ref[field]) && ref[field].some((issue) => !issue)) clean[field] = ref[field].filter(Boolean)
  }
  return clean
}

/**
 * Stamp each stored result with the id the server will resolve to that row.
 * Call it once, where results arrive from the API, before anything renumbers them.
 */
export function withServerRefIds(results) {
  if (!Array.isArray(results)) return results
  const count = (field) => {
    const seen = new Map()
    for (const r of results) {
      if (isSet(r?.[field])) seen.set(String(r[field]), (seen.get(String(r[field])) || 0) + 1)
    }
    return seen
  }
  const ids = count('id')
  const indexes = count('index')
  return results.map((r, position) => {
    if (!r || typeof r !== 'object') return r
    const byId = isSet(r.id) && ids.get(String(r.id)) === 1
    const byIndex = isSet(r.index) && indexes.get(String(r.index)) === 1 && !ids.has(String(r.index))
    // No number of its own, or a shared one: name the position outright.
    return { ...r, ...withoutUnreadableIssues(r), server_ref_id: byId ? String(r.id) : byIndex ? String(r.index) : `pos:${position}` }
  })
}

/** The id to put in a request about this row. */
export function refRequestId(ref, position = 0) {
  if (isSet(ref?.server_ref_id)) return String(ref.server_ref_id)
  if (isSet(ref?.id)) return String(ref.id)
  // Rows built from live messages: `index` is the 0-based position.
  return String((typeof ref?.index === 'number' ? ref.index : position) + 1)
}

/** The number shown to the reader: the same one on every tab. */
export function refNumber(ref, position = 0) {
  return (typeof ref?.index === 'number' ? ref.index : position) + 1
}
