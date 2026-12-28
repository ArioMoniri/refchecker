import { Fragment, useEffect, useRef, useState } from 'react'
import Button from '../common/Button'
import { Card, Checkbox, ErrorText, Field, ProgressBar } from '../Research/ui'
import { inputClass, inputStyle } from '../Research/requests'
import { apiError, formatBytes, formatTimestamp } from '../Research/format'
import { cancelCurationRun, downloadFullText, downloadFullTextFile, listCurationRuns, searchFullTextAgain, startFullText } from '../../utils/api'
import { appendFields, compactFields } from '../../utils/llmRequestFields'
import { downloadBlob, filenameFromDisposition } from '../../utils/download'
import { useCuratorStore } from '../../stores/useCuratorStore'
import FilePicker from './FilePicker'
import RetrievalTrace from './RetrievalTrace'
import { StatusText } from './CellStatus'
import { FULLTEXT_STATUS, licenceName, parseIdentifiers, plural, sortFiles } from './model'
import { useCurationRun } from './useCurationRun'

const VERSIONS = { published: 'Published version', accepted: 'Accepted manuscript', preprint: 'Preprint', unknown: 'Version not stated' }

/** What to put into a dataset for a found paper: its identifier, never a guess from a title. */
const specOf = (paper) => {
  const { doi, pmcid, pmid, arxiv_id: arxiv } = paper.ids
  return (doi && `doi:${doi}`) || pmcid || (pmid && `pmid:${pmid}`) || (arxiv && `arxiv:${arxiv}`) || ''
}

function Licence({ text }) {
  const name = licenceName(text)
  if (!text || name) return <span title={text || undefined}>{name || 'Licence not stated'}</span>
  return (
    <details>
      <summary className="cursor-pointer">Statement</summary>
      <p className="text-xs" style={{ minWidth: 200 }}>{text}</p>
    </details>
  )
}

export default function FullTextFinder() {
  const { fullTextRunId, setFullTextRun, addToDraft } = useCuratorStore()
  const { run, error: loadError, active, offline, reload } = useCurationRun('fulltext', fullTextRunId)
  const [text, setText] = useState('')
  const [files, setFiles] = useState([])
  const [rejected, setRejected] = useState([])
  const [supplements, setSupplements] = useState(true)
  const [email, setEmail] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [openIndex, setOpenIndex] = useState(null)
  const [choosing, setChoosing] = useState(null) // index of the paper whose earlier candidates are shown
  const [selected, setSelected] = useState(() => new Set())

  // The form folds away once there are results to look at.
  const [formOpen, setFormOpen] = useState(!fullTextRunId)
  const [earlier, setEarlier] = useState([])
  const results = useRef(null)
  const status = run?.status
  useEffect(() => {
    let cancelled = false
    listCurationRuns('fulltext').then((res) => { if (!cancelled) setEarlier(res.data.runs) }, () => {})
    return () => { cancelled = true }
  }, [fullTextRunId, status])

  const show = (runId) => {
    setOpenIndex(null)
    setChoosing(null)
    setSelected(new Set())
    setFullTextRun(runId)
    setFormOpen(false)
    requestAnimationFrame(() => results.current?.focus())
  }

  const papers = run?.manifest?.papers || []
  const found = papers.filter((paper) => paper.status === 'found')
  const { unique, duplicates } = parseIdentifiers(text)
  const usable = found.filter(specOf)

  const addFiles = (list) => {
    const sorted = sortFiles(list, files)
    setFiles([...files, ...sorted.accepted])
    setRejected(sorted.rejected)
  }

  const search = async () => {
    setBusy(true)
    setError(null)
    try {
      const form = appendFields(new FormData(), { identifiers: unique.join('\n'), supplements, contact_email: email.trim() })
      files.forEach((file) => form.append('files', file))
      const res = await startFullText(form)
      show(res.data.run_id)
    } catch (e) {
      setError(`The search did not start: ${apiError(e)}. Your list is unchanged; try again.`)
    } finally {
      setBusy(false)
    }
  }

  /** Search one paper of the list again; the other results stay. */
  const searchAgain = async (paper, spec) => {
    setBusy(true)
    setError(null)
    setChoosing(null)
    results.current?.focus() // the button that was used goes away
    try {
      await searchFullTextAgain(run.run_id, paper.index, compactFields({ spec, supplements, contact_email: email.trim() }))
      await reload()
    } catch (e) {
      setError(`The search did not start: ${apiError(e)}`)
    } finally {
      setBusy(false)
    }
  }

  const act = async (action) => {
    setError(null)
    try {
      const res = await action()
      if (res?.data instanceof Blob) downloadBlob(res.data, filenameFromDisposition(res.headers?.['content-disposition'], 'full_text.zip'))
      else reload()
    } catch (e) {
      setError(apiError(e, 'That did not work'))
    }
  }

  const toggle = (index) => setSelected((previous) => {
    const next = new Set(previous)
    if (!next.delete(index)) next.add(index)
    return next
  })
  const chosen = usable.filter((paper) => selected.has(paper.index))
  const progress = run?.progress || {}

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto space-y-4 p-6" style={{ maxWidth: 1180 }}>
        {(!formOpen || earlier.length > 0) && (
          <div className="flex flex-wrap items-center gap-3">
            {!formOpen && (
              <Button type="button" variant="outline" size="sm" onClick={() => {
                setFormOpen(true)
                requestAnimationFrame(() => document.getElementById('fulltext-identifiers')?.focus())
              }}>New search</Button>
            )}
            {earlier.length > 0 && (
              <label className="flex items-center gap-2 text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                Earlier searches
                <select className="px-2 py-1 rounded-lg" style={{ ...inputStyle, maxWidth: 340 }} value={fullTextRunId || ''} disabled={busy}
                  onChange={(e) => e.target.value && show(e.target.value)}>
                  <option value="">Choose a search</option>
                  {earlier.map((item) => <option key={item.run_id} value={item.run_id}>{item.label}, {formatTimestamp(item.created_at)}</option>)}
                </select>
              </label>
            )}
          </div>
        )}
        {formOpen && <Card>
          <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>
            Finds open-access copies only. It does not get past paywalls, logins or bot checks.
          </p>
          <Field label="Papers" htmlFor="fulltext-identifiers">
            <textarea id="fulltext-identifiers" rows={5} className={inputClass} style={inputStyle} value={text}
              aria-describedby="fulltext-hint" onChange={(e) => setText(e.target.value)} />
          </Field>
          <p id="fulltext-hint" className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
            One per line: DOI, PMID, PMCID, arXiv ID or title. A title needs a second detail to be matched: title | first author | year.
            {duplicates > 0 && ` ${plural(duplicates, 'duplicate')} will be left out.`}
          </p>
          <FilePicker onFiles={addFiles} label="Add your own files" />
          {files.length > 0 && (
            <ul className="text-sm space-y-1">
              {files.map((file, index) => (
                <li key={`${file.name}${file.size}`} className="flex items-center gap-2">
                  <span className="truncate">{file.name}</span>
                  <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{formatBytes(file.size)}</span>
                  <Button type="button" variant="ghost" size="sm" aria-label={`Remove ${file.name}`}
                    onClick={() => setFiles(files.filter((_, i) => i !== index))}>Remove</Button>
                </li>
              ))}
            </ul>
          )}
          {rejected.map((message) => <ErrorText key={message}>{message}</ErrorText>)}
          <div className="grid gap-3 md:grid-cols-2">
            <Checkbox id="fulltext-supplements" checked={supplements} onChange={setSupplements}
              label="Include supplementary files" />
            <Field label="Contact e-mail for Unpaywall (optional)" htmlFor="fulltext-email">
              <input id="fulltext-email" type="email" autoComplete="email" className={inputClass} style={inputStyle} value={email}
                onChange={(e) => setEmail(e.target.value)} />
              <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                Unpaywall asks for one; without it this source is skipped. Used for this search and not stored.
              </p>
            </Field>
          </div>
          <div className="flex items-center gap-2">
            <Button type="button" loading={busy} disabled={active || (!unique.length && !files.length)} onClick={() => search()}>Find full text</Button>
          </div>
        </Card>}
        <ErrorText>{error || loadError}</ErrorText>

        {run && (
          <div ref={results} tabIndex={-1} className="focus:outline-none" style={{ minHeight: 44 }} aria-live="polite">
            {active ? (
              <div className="flex items-center gap-3">
                <div className="flex-1">
                  <ProgressBar completed={progress.completed || 0} total={progress.total || run.papers_total || 0}
                    label={progress.step ? `Trying ${progress.step}` : 'Searching'} />
                </div>
                <Button type="button" size="sm" variant="outline" onClick={() => act(() => cancelCurationRun(run.run_id))}>Stop</Button>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span>
                  {run.status === 'cancelled' ? 'Stopped. ' : ''}{found.length} of {plural(papers.length, 'paper')} found.
                  {run.error ? ` ${run.error}` : ''}
                </span>
                <Button type="button" size="sm" variant="outline" disabled={!papers.length} onClick={() => act(() => downloadFullText(run.run_id))}>Download all</Button>
                <Button type="button" size="sm" variant="outline" disabled={!usable.length}
                  onClick={() => addToDraft((chosen.length ? chosen : usable).map((paper) => ({ spec: specOf(paper), title: paper.ids.title })))}>
                  Use {chosen.length ? plural(chosen.length, 'paper') : 'all found papers'} in a dataset
                </Button>
              </div>
            )}
            {offline && <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>Live updates lost. Checking every few seconds.</p>}
          </div>
        )}

        {papers.length === 0 ? (
          !active && !run && <p className="text-sm" style={{ color: 'var(--color-text-secondary)' }}>No papers searched yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-xl" style={{ border: '1px solid var(--color-border)' }}>
            <table className="w-full text-sm" style={{ color: 'var(--color-text-primary)' }}>
              <caption className="sr-only">Results of the full-text search</caption>
              <thead style={{ backgroundColor: 'var(--color-bg-secondary)', color: 'var(--color-text-secondary)' }}>
                <tr className="text-left text-xs">
                  <th className="p-2" scope="col"><span className="sr-only">Select</span></th>
                  {['Status', 'Paper', 'Source and version', 'Licence', 'Files', 'Actions'].map((name) => (
                    <th key={name} scope="col" className="p-2 font-medium">{name}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {papers.map((paper) => {
                  const main = paper.files.find((file) => file.role === 'main')
                  const open = openIndex === paper.index
                  const others = (paper.choices || []).filter((item) => item.spec !== paper.searched_as)
                  const candidates = choosing === paper.index ? others : paper.candidates
                  return (
                    <Fragment key={paper.index}>
                      <tr className="align-top" style={{ borderTop: '1px solid var(--color-border)' }}>
                        <td className="p-2">
                          {paper.status === 'found' && specOf(paper) && (
                            <input type="checkbox" aria-label={`Select ${paper.ids.title || paper.requested}`}
                              checked={selected.has(paper.index)} onChange={() => toggle(paper.index)} />
                          )}
                        </td>
                        <td className="p-2"><StatusText>{FULLTEXT_STATUS[paper.status] || paper.status}</StatusText></td>
                        <td className="p-2" style={{ minWidth: 180 }}>
                          <div>{paper.ids.title || paper.requested}</div>
                          <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                            {paper.status !== 'found' && <span className="block" style={{ color: 'var(--color-text-primary)' }}>{paper.message}</span>}
                            You entered: {paper.requested}{paper.searched_as && paper.searched_as !== paper.requested ? `. Searched as ${paper.searched_as}` : ''}
                            {paper.ids.resolved_by?.startsWith('title') && '. Matched by title: check that this is the right paper.'}
                          </div>
                          {candidates.length > 0 && (
                            <ul className="mt-2 space-y-1 text-xs">
                              {candidates.map((item) => (
                                <li key={item.spec} className="flex items-start gap-2">
                                  <Button type="button" size="sm" variant="outline" className="whitespace-nowrap flex-shrink-0" aria-label={`Use this paper: ${item.title}, ${item.spec}`} disabled={active || busy} onClick={() => searchAgain(paper, item.spec)}>Use this paper</Button>
                                  <span>{item.title} ({[item.authors[0], item.year].filter(Boolean).join(', ')}) {item.spec}</span>
                                </li>
                              ))}
                            </ul>
                          )}
                        </td>
                        <td className="p-2" style={{ minWidth: 130 }}>
                          {main ? <>{main.source}<div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{VERSIONS[main.version]}{main.version_note ? `. ${main.version_note}` : ''}</div></> : null}
                        </td>
                        <td className="p-2" style={{ minWidth: 90 }}>{main ? <Licence text={main.license} /> : null}</td>
                        <td className="p-2">
                          {paper.files.map((file) => (
                            <button key={file.file_id} type="button" className="block text-left underline text-xs py-1 truncate" style={{ maxWidth: 150 }} title={file.name}
                              onClick={() => act(() => downloadFullTextFile(run.run_id, paper.index, file.file_id))}>
                              {file.role === 'main' ? file.kind.toUpperCase().replace('JATS', 'XML') : file.name}
                            </button>
                          ))}
                          {main && (
                            <button type="button" className="block text-left underline text-xs py-1"
                              onClick={() => act(() => downloadFullTextFile(run.run_id, paper.index, 'text'))}>Plain text</button>
                          )}
                          {paper.supplements.length > 0 && (
                            <span className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
                              {paper.supplements.filter((s) => s.status === 'fetched').length} of {paper.supplements.length} supplements
                            </span>
                          )}
                        </td>
                        <td className="p-2 whitespace-nowrap">
                          <Button type="button" size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpenIndex(open ? null : paper.index)}>
                            {open ? 'Hide steps' : 'Show steps'}
                          </Button>
                          {others.length > 0 && (
                            <Button type="button" size="sm" variant="ghost" aria-expanded={choosing === paper.index} disabled={active || busy}
                              onClick={() => setChoosing(choosing === paper.index ? null : paper.index)}>Choose another paper</Button>
                          )}
                          {paper.status === 'could_not_check' && (
                            <Button type="button" size="sm" variant="ghost" disabled={active || busy} onClick={() => searchAgain(paper, paper.searched_as || paper.requested)}>Try again</Button>
                          )}
                        </td>
                      </tr>
                      {open && (
                        <tr style={{ backgroundColor: 'var(--color-bg-secondary)' }}>
                          <td />
                          <td colSpan={6} className="p-3">
                            <div className="curator-reveal">
                              <RetrievalTrace trace={paper.trace} supplements={paper.supplements} warnings={paper.warnings} notice={main ? paper.notice : ''} />
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
