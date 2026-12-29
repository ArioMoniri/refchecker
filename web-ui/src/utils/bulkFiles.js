import { countLabel } from './formatters'

/** What the check form accepts, one file at a time or many. */
export const PAPER_EXTENSIONS = [
  '.pdf', '.txt', '.tex', '.latex', '.bib', '.bbl',
  '.docx', '.odt', '.rtf', '.md', '.markdown', '.html', '.htm',
]

/** The server's default limit for one batch (MAX_BATCH_SIZE). */
export const MAX_BATCH = 1000

const endsWith = (name, list) => list.some((ext) => String(name || '').toLowerCase().endsWith(ext))
export const isZip = (name) => endsWith(name, ['.zip'])
export const isPaperFile = (name) => endsWith(name, PAPER_EXTENSIONS)

/**
 * Add files to the bulk list. Returns the new list and one sentence for each
 * reason why something was left out, so nothing goes missing unnoticed.
 */
export function addBulkFiles(current, added) {
  const messages = []
  const usable = added.filter((f) => isPaperFile(f.name) || isZip(f.name))
  const refused = added.length - usable.length
  if (refused > 0) {
    const names = added.filter((f) => !usable.includes(f)).slice(0, 3).map((f) => f.name).join(', ')
    messages.push(`${countLabel(refused, 'file')} left out, the format is not supported: ${names}${refused > 3 ? ' and others' : ''}.`)
  }
  const all = [...current, ...usable]
  const archive = all.find((f) => isZip(f.name))
  if (archive && all.length > 1) {
    // The server unpacks an archive only when it is sent by itself.
    const papers = all.filter((f) => !isZip(f.name))
    messages.push('A ZIP archive has to be checked by itself. Add it alone, or add the files it holds.')
    return { files: papers.length > 0 ? papers.slice(0, MAX_BATCH) : [archive], messages }
  }
  if (all.length > MAX_BATCH) {
    messages.push(`Only the first ${MAX_BATCH} files are listed. Check the other ${all.length - MAX_BATCH} in another batch.`)
  }
  return { files: all.slice(0, MAX_BATCH), messages }
}
