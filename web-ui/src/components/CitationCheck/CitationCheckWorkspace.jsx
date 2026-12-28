import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { exportCitationCheck } from '../../utils/api'
import { downloadBlob, filenameFromDisposition } from '../../utils/download'
import { useGesturePinchZoom } from '../../utils/useGesturePinchZoom'
import { useConfigStore } from '../../stores/useConfigStore'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { FindBar, ZoomControls } from '../common/ViewerControls'
import NativePdfViewer from '../MainPanel/NativePdfViewer'
import ClaimFilters from './ClaimFilters'
import ClaimList from './ClaimList'
import ClaimStartForm from './ClaimStartForm'
import EvidenceView from './EvidenceView'
import Menu from './Menu'
import PageMarks from './PageMarks'
import ReferenceTierList from './ReferenceTierList'
import {
  EMPTY_FILTERS, SHORT_LABELS, countsLine, filterClaims, hasFilters, isReviewed, readPreference, notCovered, runMessage, savePreference,
  scrollBehavior, sentenceMarks, usageLine, verdictOf,
} from './citationCheck'

const ZOOM = { min: 0.5, max: 3, step: 0.15 }
const PDF_MIN = 440
const PANEL_MIN = 420
const NEXT_BATCH = 50
const SHORTCUTS = [
  ['j', 'Next claim'], ['k', 'Previous claim'], ['Enter', 'Open the claim'], ['r', 'Mark as reviewed, or undo'], ['u', 'Next claim not yet reviewed'],
  ['f', 'Filters'], ['F6', 'Move between document and results'], ['Ctrl F', 'Find in document'], ['Ctrl + or -', 'Zoom document'], ['Esc', 'Close the top layer'],
]

function useNarrow() {
  const query = '(max-width: 1023px)'
  const [narrow, setNarrow] = useState(() => Boolean(window.matchMedia?.(query)?.matches))
  useEffect(() => {
    const media = window.matchMedia?.(query)
    if (!media?.addEventListener) return undefined
    const update = () => setNarrow(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [])
  return narrow
}

/** While a repeated run has no claims yet, keep showing the earlier ones instead of an empty list. */
function useSteadyRun(run, active) {
  const [earlier, setEarlier] = useState(null)
  if (run?.claims?.length && run !== earlier) setEarlier(run)
  if (active && !run?.claims?.length && earlier) return { ...earlier, state: 'running', updating: true }
  return run
}

const isTyping = (target) => Boolean(target?.closest?.('input, textarea, select, [contenteditable="true"]'))

export default function CitationCheckWorkspace({ checkId, paperTitle, state, onClose, onOpenCorrections }) {
  const { data, error, offline, starting, start, stop, review, upload, removeUpload, refresh, clearError } = state
  const active = Boolean(data?.active)
  const run = useSteadyRun(data?.run || null, active)
  const claims = useMemo(() => run?.claims || [], [run])
  const reviews = useMemo(() => data?.reviews || {}, [data])
  const hasModel = useConfigStore((s) => Boolean(s.getSelectedExtractionConfig?.() || s.getSelectedConfig?.()))

  const [tab, setTab] = useState(null)                       // null until the user chooses
  const [view, setView] = useState('list')                   // list | evidence
  const [selectedId, setSelectedId] = useState(null)
  const [origin, setOrigin] = useState('panel')              // the side a selection came from is not scrolled
  const [filters, setFilters] = useState(EMPTY_FILTERS)
  const [openReference, setOpenReference] = useState(null)
  const [tiers, setTiers] = useState([])                     // tiers shown in the References tab; empty: all
  const [pdf, setPdf] = useState('loading')                  // loading | ready | none
  const [zoom, setZoom] = useState(1)
  const [find, setFind] = useState(null)
  const [findOpen, setFindOpen] = useState(false)
  const [findText, setFindText] = useState('')
  const [split, setSplit] = useState(() => readPreference('split', 0.57))
  const [help, setHelp] = useState(false)
  const [singleKeys, setSingleKeys] = useState(() => readPreference('single-keys', true))
  const [pane, setPane] = useState('results')                // below 1024px one pane shows at a time
  const [notice, setNotice] = useState('')
  const [exportError, setExportError] = useState(null)
  const narrow = useNarrow()

  const root = useRef(null)
  const heading = useRef(null)
  const panes = useRef(null)
  const documentPane = useRef(null)
  const documentScroll = useRef(null)
  const resultsPane = useRef(null)
  const panelScroll = useRef(null)
  const list = useRef(null)
  const filterButton = useRef(null)
  const findInput = useRef(null)
  useGesturePinchZoom(documentScroll, setZoom, ZOOM)

  const currentTab = tab || (claims.length ? 'claims' : 'references')
  const shown = useMemo(() => filterClaims(claims, filters, reviews), [claims, filters, reviews])
  const filtered = hasFilters(filters)
  const marks = useMemo(() => sentenceMarks(run, filtered ? new Set(shown.map((claim) => claim.id)) : null), [run, filtered, shown])
  const selected = claims.find((claim) => claim.id === selectedId) || null
  const position = shown.findIndex((claim) => claim.id === selectedId)
  const sentences = useMemo(() => new Map((run?.sentences || []).map((sentence) => [sentence.id, sentence])), [run])
  const cited = useMemo(() => new Set(claims.map((claim) => claim.sentence_id)).size, [claims])
  const reviewedCount = claims.filter((claim) => isReviewed(reviews, claim.id)).length

  useEffect(() => {
    heading.current?.focus()
    const previous = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    document.body.classList.add('cc-open')
    return () => {
      document.body.style.overflow = previous
      document.body.classList.remove('cc-open')
    }
  }, [])

  // Settings opens above this window. Until it closes this one takes no keys and no focus.
  const settingsOpen = useSettingsStore((s) => Boolean(s.isSettingsOpen))
  const beforeSettings = useRef(null)
  useLayoutEffect(() => {
    if (!settingsOpen) return undefined
    beforeSettings.current = document.activeElement
    const own = root.current
    const title = heading.current
    const dialog = [...document.querySelectorAll('[role="dialog"], .fixed.inset-0.z-50')].find((item) => !own?.contains(item))
    const first = dialog?.querySelector('button, input, select, textarea, a[href]')
    first?.focus()
    return () => {
      requestAnimationFrame(() => {
        const target = beforeSettings.current
        ;(target?.isConnected && own?.contains(target) ? target : title)?.focus()
      })
    }
  }, [settingsOpen])

  // Say what happened in a run: its start, every ten results, its end.
  const spoken = useRef({ state: null, tens: 0 })
  useEffect(() => {
    if (!run) return
    const done = (run.counts?.claims || 0) - (run.counts?.pending || 0)
    const tens = Math.floor(done / 10)
    if (run.state !== spoken.current.state || (run.state === 'running' && tens > spoken.current.tens)) {
      if (spoken.current.state !== null) setNotice(runMessage(run))
      spoken.current = { state: run.state, tens }
    }
  }, [run])

  const select = useCallback((claimId, from = 'panel') => {
    setOrigin(from)
    setSelectedId(claimId)
  }, [])

  const step = useCallback((offset) => {
    if (!shown.length) return
    const next = position < 0 ? (offset > 0 ? 0 : shown.length - 1) : position + offset
    if (next < 0 || next >= shown.length) return
    setTab('claims')
    select(shown[next].id)
  }, [shown, position, select])

  const nextOpen = useCallback(() => {
    const order = [...shown.slice(position + 1), ...shown.slice(0, Math.max(0, position))]
    const next = order.find((claim) => claim.verdict && !isReviewed(reviews, claim.id))
    if (next) {
      setTab('claims')
      select(next.id)
    } else {
      setNotice('No other claim is waiting for review.')
    }
  }, [shown, position, reviews, select])

  // Only a claim that is on the screen can be marked: a filter may hide the selected one.
  const markable = Boolean(selected?.verdict) && currentTab === 'claims' && (view === 'evidence' || position >= 0)
  const [saving, setSaving] = useState(false)
  const toggleReview = useCallback(async () => {
    if (!markable || saving) return
    setSaving(true)
    const value = !isReviewed(reviews, selected.id)
    if (await review(selected, value)) setNotice(value ? 'Marked as reviewed' : 'Review mark removed')
    setSaving(false)
  }, [markable, saving, selected, reviews, review])

  const selectMark = useCallback((mark) => {
    if (mark.dimmed) {
      setFilters(EMPTY_FILTERS)
      setNotice('Filters cleared to show this sentence.')
    }
    setTab('claims')
    setView('evidence')
    setPane((value) => (value === 'document' ? 'results' : value))
    select(mark.firstClaimId, 'document')
  }, [select])

  // Bring the selected sentence into view. A sentence that was not located leaves the document where it is.
  // Zooming or switching panes puts the same sentence back in place without travelling to it.
  const sentenceId = selected?.sentence_id
  const landed = useRef({ pane })
  useEffect(() => {
    if (!sentenceId || pdf !== 'ready' || origin === 'document') return undefined
    const frame = requestAnimationFrame(() => {
      const mark = documentScroll.current?.querySelector(`[data-mark="${sentenceId}"]`)
      const moved = landed.current.sentenceId !== sentenceId && landed.current.pane === pane
      landed.current = { sentenceId, pane }
      mark?.scrollIntoView?.({ block: 'center', behavior: moved ? scrollBehavior(mark, documentScroll.current) : 'auto' })
    })
    return () => cancelAnimationFrame(frame)
  }, [sentenceId, selectedId, pdf, origin, zoom, pane])

  // A claim always opens at its verdict, whatever was scrolled before.
  useEffect(() => {
    if (view === 'evidence' && panelScroll.current) panelScroll.current.scrollTop = 0
  }, [view, selectedId, currentTab])

  const overlay = useCallback((page) => (
    <PageMarks marks={marks} selectedId={sentenceId} onSelect={selectMark} {...page} />
  ), [marks, sentenceId, selectMark])

  const startRun = useCallback((options = {}) => {
    const limits = run?.limits || {}
    setTab('claims')
    return start({
      max_claims: limits.max_claims || data.defaults.max_claims,
      ...(limits.max_tokens ? { max_tokens: limits.max_tokens } : {}),
      ...(limits.max_usd ? { max_usd: limits.max_usd } : {}),
      ...options,
    })
  }, [run, start, data])

  const download = async (format, closeMenu) => {
    closeMenu()
    setExportError(null)
    try {
      const response = await exportCitationCheck(checkId, format)
      downloadBlob(response.data, filenameFromDisposition(response.headers?.['content-disposition'], `citation-check-${checkId}.${format}`))
    } catch {
      setExportError('The export could not be created. Try again.')
    }
  }

  const openFind = () => {
    if (pdf !== 'ready') return
    setPane('document')
    setFindOpen(true)
    requestAnimationFrame(() => findInput.current?.focus())
  }
  const closeFind = () => { setFindOpen(false); setFindText(''); find?.clear?.() }
  const zoomBy = (amount) => setZoom((value) => Math.min(ZOOM.max, Math.max(ZOOM.min, Number((value + amount).toFixed(2)))))

  const backToList = useCallback(() => {
    setView('list')
    requestAnimationFrame(() => list.current?.focus({ preventScroll: true }))
  }, [])

  const closeTop = () => {
    if (help) setHelp(false)
    else if (findOpen) closeFind()
    else if (currentTab === 'claims' && view === 'evidence') backToList()
    else onClose()
  }

  const onKeyDown = (event) => {
    if (settingsOpen) return
    const command = event.ctrlKey || event.metaKey
    if (event.key === 'Escape') {
      event.stopPropagation()
      event.preventDefault()
      closeTop()
      return
    }
    if (event.key === 'Tab') {
      const items = [...root.current.querySelectorAll('button, a[href], input, select, textarea, summary, [tabindex]')]
        .filter((item) => !item.disabled && item.tabIndex >= 0 && item.getClientRects().length)
      if (!items.length) return
      const edge = event.shiftKey ? items[0] : items[items.length - 1]
      if (document.activeElement === edge || (event.shiftKey && document.activeElement === heading.current)) {
        event.preventDefault()
        ;(event.shiftKey ? items[items.length - 1] : items[0]).focus()
      }
      return
    }
    if (event.key === 'F6') {
      event.preventDefault()
      const target = documentPane.current?.contains(document.activeElement) ? resultsPane.current : documentPane.current
      ;(target || resultsPane.current)?.focus()
      return
    }
    if (command && event.key.toLowerCase() === 'f') { event.preventDefault(); openFind(); return }
    if (command && (event.key === '+' || event.key === '=')) { event.preventDefault(); zoomBy(ZOOM.step); return }
    if (command && event.key === '-') { event.preventDefault(); zoomBy(-ZOOM.step); return }
    if (command || event.altKey || isTyping(event.target)) return
    const inList = list.current?.contains(event.target)
    if (inList && event.key === 'ArrowDown') { event.preventDefault(); step(1); return }
    if (inList && event.key === 'ArrowUp') { event.preventDefault(); step(-1); return }
    if (inList && event.key === 'Enter' && selected) { event.preventDefault(); setView('evidence'); return }
    if (!singleKeys) return
    // Enter opens the selected claim, so the keys that select one put the focus in the list.
    const inTheList = (move) => () => {
      move()
      if (view === 'list') requestAnimationFrame(() => list.current?.focus({ preventScroll: true }))
    }
    const actions = { j: inTheList(() => step(1)), k: inTheList(() => step(-1)), r: toggleReview, u: inTheList(nextOpen), f: () => { setTab('claims'); requestAnimationFrame(() => filterButton.current?.focus()) }, '?': () => setHelp(true) }
    if (actions[event.key]) { event.preventDefault(); actions[event.key]() }
  }

  // When the focused element disappears the browser moves the focus to the page body.
  // The keys keep working from there, unless a window above this one is open.
  const keys = useRef(onKeyDown)
  useEffect(() => { keys.current = onKeyDown })
  useEffect(() => {
    const listen = (event) => {
      if (event.target === document.body && !document.querySelector('[role="dialog"]:not(.cc-root)')) keys.current(event)
    }
    document.addEventListener('keydown', listen)
    return () => document.removeEventListener('keydown', listen)
  }, [])

  const moveDivider = (clientX) => {
    const box = panes.current?.getBoundingClientRect()
    if (!box?.width) return
    const left = Math.min(Math.max(clientX - box.left, PDF_MIN), box.width - PANEL_MIN)
    setSplit(left / box.width)
  }
  const saveSplit = () => savePreference('split', split)
  const onDividerKey = (event) => {
    const box = panes.current?.getBoundingClientRect()
    if (!box?.width) return
    const now = box.left + split * box.width
    const targets = { ArrowLeft: now - 24, ArrowRight: now + 24, Home: box.left, End: box.right }
    if (event.key in targets) { event.preventDefault(); moveDivider(targets[event.key]) }
  }

  const showDocument = pdf !== 'none' && (!narrow || pane === 'document')
  const showResults = pdf === 'none' || !narrow || pane === 'results'
  const uploadProps = {
    onUpload: upload, onRemove: removeUpload, disabled: active || starting, maxMb: data?.defaults?.max_upload_mb, hasModel: hasModel && claims.length > 0,
    onStored: () => { if (hasModel && claims.length) startRun() },
  }

  const showBlocked = () => {
    const blocked = data.references.filter((row) => ['major', 'could_not_check'].includes(row.tier) && !data.uploads?.[row.ref_id])
    // The upload button is inside an open reference, so open the first one that needs a file.
    setOpenReference((blocked.find((row) => row.status === 'hallucination') || blocked[0])?.ref_id ?? null)
    setTiers(['major', 'could_not_check'])
    setTab('references')
  }
  const messages = []
  if (error) messages.push({ key: 'error', text: error, alert: true, action: ['Dismiss', clearError] })
  if (exportError) messages.push({ key: 'export', text: exportError, alert: true, action: ['Dismiss', () => setExportError(null)] })
  if (offline) messages.push({ key: 'offline', text: 'Connection lost. Checking for updates.' })
  if (run && !active && claims.length) {
    const outside = run.counts?.reasons?.over_limit || 0
    const stopCode = run.stop_reason?.code
    const changed = Object.values(data.changed_uploads || {})
    const dated = (run.finished_at || run.started_at || '').slice(0, 10)
    if (changed.length && !data.stale) messages.push({ key: 'files', text: `${changed.includes('removed') ? 'A file these results are based on was removed' : 'Your files changed'} after this run. Results are from ${dated}.`, action: ['Check again', () => startRun()] })
    if (data.stale) messages.push({ key: 'stale', text: `The references changed after this run. Results are from ${dated}.`, action: ['Check again', () => startRun()] })
    if (outside && stopCode === 'incomplete') messages.push({ key: 'incomplete', text: run.stop_reason.message, alert: true, action: ['Try again', () => startRun()] })
    if (run.state === 'partial' && stopCode !== 'limit' && outside) {
      const next = Math.min(NEXT_BATCH, outside)
      messages.push({ key: 'limit', text: runMessage(run), action: [`Check the next ${next}`, () => startRun({ max_claims: Math.min(run.limits.max_claims + next, data.defaults.max_claims_limit) })] })
    } else if (['partial', 'cancelled', 'interrupted', 'failed'].includes(run.state)) {
      const failed = run.state === 'failed' || stopCode === 'incomplete'
      messages.push({ key: 'state', text: runMessage(run), alert: failed, action: [failed ? 'Try again' : 'Continue', () => startRun()] })
    }
    const missing = (data.vocabulary.needs_text || []).reduce((sum, reason) => sum + (run.counts?.reasons?.[reason] || 0), 0)
    if (missing) messages.push({ key: 'text', text: `${missing} ${missing === 1 ? 'claim needs' : 'claims need'} the full text of the reference.`, action: ['Show them', () => { setFilters({ ...EMPTY_FILTERS, verdicts: ['not_checked'] }); setTab('claims'); setView('list') }] })
    if (claims.length === reviewedCount) messages.push({ key: 'reviewed', text: `All ${claims.length} claims are marked as reviewed.` })
  }

  const claimPanel = () => {
    if (!data.finished) return <p className="cc-section">The references are still being checked. Claims can be checked when that is done.</p>
    if (run?.state === 'abstained' && !active) return <p className="cc-section">{runMessage(run)}</p>
    if (!claims.length && !active) {
      return data.can_edit
        ? <ClaimStartForm checkId={checkId} defaults={data.defaults} starting={starting} onStart={start} onShowBlocked={showBlocked} />
        : <p className="cc-section">The owner of this check has not compared the claims yet.</p>
    }
    if (!claims.length) return <p className="cc-section cc-secondary">Splitting sentences into claims</p>
    if (view === 'evidence' && selected) {
      const sentence = sentences.get(selected.sentence_id)
      return (
        <div className="cc-clip"><EvidenceView
          claim={selected} sentence={sentence} reference={data.references.find((row) => row.ref_id === selected.ref_id)}
          group={claims.filter((claim) => claim.group_id === selected.group_id && claim.text === selected.text)}
          vocabulary={data.vocabulary} reviews={reviews} located={pdf === 'none' || Boolean(sentence?.rects?.length)}
          upload={data.uploads[selected.ref_id]} changedUploads={data.changed_uploads} canEdit={data.can_edit} busy={active || starting} maxMb={data.defaults.max_upload_mb} hasModel={hasModel}
          claimCount={claims.filter((claim) => claim.ref_id === selected.ref_id).length}
          onBack={backToList} onUpload={upload} onRemoveUpload={removeUpload} onStored={uploadProps.onStored}
          onShowReference={() => { setOpenReference(selected.ref_id); setTab('references') }}
          onSelectClaim={(id) => select(id)} onShowDocument={narrow && pdf === 'ready' ? () => { setOrigin('panel'); setPane('document') } : null}
        /></div>
      )
    }
    if (!shown.length) {
      return (
        <div className="cc-section">
          <p>No claims match these filters.</p>
          <button type="button" className="cc-link" onClick={() => setFilters(EMPTY_FILTERS)}>Clear filters</button>
        </div>
      )
    }
    return (
      <>
        <ClaimList
          claims={shown} sentences={run.sentences} references={data.references} reviews={reviews} vocabulary={data.vocabulary} changedUploads={data.changed_uploads}
          selectedId={selectedId} onSelect={select} onOpen={() => setView('evidence')} listRef={list} scrollToSelection live={active}
        />
        {run.counts?.total_is_lower_bound && <p className="cc-section cc-small cc-secondary">{data.vocabulary.lower_bound}</p>}
        {run.style?.numbering_text && <p className="cc-section cc-small cc-secondary">{run.style.numbering_text}</p>}
        {notCovered(run) && <p className="cc-section cc-small cc-secondary">{notCovered(run)}</p>}
        {run.unresolved?.length > 0 && (
          <details className="cc-section">
            <summary style={{ cursor: 'pointer' }}>{`${run.unresolved.length} ${run.unresolved.length === 1 ? 'citation' : 'citations'} not matched to the reference list`}</summary>
            <ul style={{ margin: '8px 0 0', paddingLeft: 18 }}>
              {run.unresolved.map((item, index) => <li key={index}>{`${item.page ? `Page ${item.page}: ` : ''}${item.token}. ${item.reason_text}`}</li>)}
            </ul>
          </details>
        )}
      </>
    )
  }

  const tabs = [['references', 'References', data?.references?.length], ['claims', 'Claims', claims.length || null]]
  return (
    <div
      ref={root} className="cc-root" role="dialog" aria-modal="true" aria-labelledby="cc-heading" onKeyDown={onKeyDown} inert={settingsOpen}
    >
      <header className="cc-bar">
        <h1 id="cc-heading" ref={heading} tabIndex={-1} className="cc-title" style={{ margin: 0 }}>Citation check</h1>
        <span className="cc-truncate cc-secondary cc-grow"><span className="cc-wide-only">{paperTitle}</span></span>
        {usageLine(run?.usage) && <span className="cc-small cc-secondary cc-wide-only" title="Counted by the provider. Cost is an estimate.">{usageLine(run.usage)}</span>}
        <Menu label="Export" disabled={!run?.counts}>
          {(closeMenu) => (
            <>
              <button type="button" className="cc-option" onClick={() => download('json', closeMenu)}>JSON, full audit</button>
              <button type="button" className="cc-option" onClick={() => download('csv', closeMenu)}>CSV, one row per claim</button>
              <p className="cc-small cc-secondary" style={{ margin: '4px 6px' }}>Always includes every claim, whatever the filters show.</p>
            </>
          )}
        </Menu>
        <button type="button" className="cc-button" onClick={() => setHelp((value) => !value)} aria-expanded={help}>Shortcuts</button>
        <button type="button" className="cc-button" onClick={onClose}>Close</button>
      </header>

      <div
        ref={panes} className="cc-panes"
        style={{ gridTemplateColumns: showDocument && showResults ? `minmax(${PDF_MIN}px, ${split}fr) 8px minmax(${PANEL_MIN}px, ${1 - split}fr)` : 'minmax(0, 1fr)' }}
      >
        {pdf !== 'none' && (
          <section ref={documentPane} tabIndex={-1} className="cc-pane cc-document" aria-label="Document" style={{ display: showDocument ? undefined : 'none' }}>
            <div className="cc-bar cc-toolbar">
              {narrow && <button type="button" className="cc-button" onClick={() => setPane('results')}>Results</button>}
              <ZoomControls zoom={zoom} min={ZOOM.min} max={ZOOM.max} onZoomIn={() => zoomBy(ZOOM.step)} onZoomOut={() => zoomBy(-ZOOM.step)} onReset={() => setZoom(1)} />
              {findOpen ? (
                <FindBar
                  value={findText} onChange={(value) => { setFindText(value); find?.setQuery?.(value) }} matchCount={find?.matchCount || 0} currentMatch={find?.current || 0}
                  onPrev={() => find?.prev?.()} onNext={() => find?.next?.()} onClose={closeFind} inputRef={findInput}
                />
              ) : <button type="button" className="cc-button" onClick={openFind} disabled={pdf !== 'ready'}>Find</button>}
              <span className="cc-small cc-secondary cc-truncate">
                {claims.length > 0 && pdf === 'ready' ? `${marks.length} of ${cited} sentences located` : ''}
              </span>
            </div>
            <div ref={documentScroll} className="cc-scroll">
              <NativePdfViewer
                checkId={checkId} zoom={zoom} onUnavailable={() => setPdf('none')} onLocated={() => setPdf('ready')}
                onFindController={setFind} renderPageOverlay={overlay}
              />
            </div>
          </section>
        )}
        {showDocument && showResults && (
          <div
            className="cc-divider" role="separator" tabIndex={0} aria-orientation="vertical" aria-label="Width of the document"
            aria-valuenow={Math.round(split * 100)} aria-valuemin={0} aria-valuemax={100}
            onKeyDown={onDividerKey} onKeyUp={saveSplit}
            onPointerDown={(event) => { event.preventDefault(); event.currentTarget.setPointerCapture?.(event.pointerId) }}
            onPointerMove={(event) => { if (event.currentTarget.hasPointerCapture?.(event.pointerId)) moveDivider(event.clientX) }}
            onPointerUp={saveSplit}
          />
        )}
        <section ref={resultsPane} tabIndex={-1} className="cc-pane" aria-label="Results" style={{ display: showResults ? undefined : 'none' }}>
          <div className="cc-bar cc-toolbar">
            {narrow && pdf !== 'none' && <button type="button" className="cc-button" onClick={() => setPane('document')}>Document</button>}
            <div className="cc-tabs" role="tablist" aria-label="Results">
              {tabs.map(([key, label, count], index) => (
                <button
                  key={key} id={`cc-tab-${key}`} type="button" role="tab" className="cc-tab" aria-selected={currentTab === key} aria-controls="cc-tabpanel"
                  tabIndex={currentTab === key ? 0 : -1} onClick={() => setTab(key)}
                  onKeyDown={(event) => {
                    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
                    event.preventDefault()
                    const other = tabs[1 - index][0]
                    setTab(other)
                    document.getElementById(`cc-tab-${other}`)?.focus()
                  }}
                >
                  {label}{count ? ` ${count}` : ''}
                </button>
              ))}
            </div>
            <span className="cc-grow" />
            {claims.length > 0 && !active && data.can_edit && (
              <Menu label="Check again" disabled={starting}>
                {(closeMenu) => (
                  <>
                    <button type="button" className="cc-option" onClick={() => { closeMenu(); startRun() }}>Update, keep unchanged results</button>
                    <button type="button" className="cc-option" onClick={() => { closeMenu(); startRun({ use_cache: false }) }}>Ask the model again for every claim</button>
                    <p className="cc-small cc-secondary" style={{ margin: '4px 6px' }}>Answers can differ between runs.</p>
                  </>
                )}
              </Menu>
            )}
          </div>
          {active && (
            <div className="cc-bar cc-progress">
              <span className="cc-small">{runMessage(run)}</span>
              {run?.counts?.claims && !run.updating
                ? <progress aria-label="Claims checked" max={run.counts.claims} value={run.counts.claims - (run.counts.pending || 0)} />
                : <progress aria-label="Claims checked" />}
              {data.can_edit && <button type="button" className="cc-button" disabled={data.stopping} onClick={stop}>{data.stopping ? 'Stopping after the calls in progress' : 'Stop'}</button>}
            </div>
          )}
          {messages.map((message) => (
            <div key={message.key} className="cc-note cc-alert cc-fade" role={message.alert ? 'alert' : undefined}>
              <span className="cc-grow">{message.text}</span>
              {message.action && (message.alert && message.key !== 'state' ? true : data?.can_edit) && (
                <button type="button" className="cc-button" disabled={starting} onClick={message.action[1]}>{message.action[0]}</button>
              )}
            </div>
          ))}
          {data && currentTab === 'claims' && claims.length > 0 && view === 'list' && (
            <p className="cc-small cc-secondary" style={{ flex: 'none', margin: 0, padding: '6px 12px 0' }}>{countsLine(run)}</p>
          )}
          {data && currentTab === 'claims' && claims.length > 0 && view === 'list' && (
            <ClaimFilters filters={filters} onChange={setFilters} bases={data.vocabulary.bases} references={data.references} shown={shown.length} total={claims.length} buttonRef={filterButton} />
          )}
          <div ref={panelScroll} id="cc-tabpanel" role="tabpanel" aria-labelledby={`cc-tab-${currentTab}`} className="cc-scroll">
            {!data && (error
              ? <div className="cc-section"><button type="button" className="cc-button" onClick={refresh}>Try again</button></div>
              : <p className="cc-section cc-secondary">Loading results</p>)}
            {data && currentTab === 'references' && (
              <ReferenceTierList
                rows={data.references} counts={data.tier_counts} claims={claims} uploads={data.uploads} openId={openReference} onToggle={setOpenReference}
                onShowClaims={(refId) => { setFilters({ ...EMPTY_FILTERS, refId }); setView('list'); setTab('claims') }}
                onOpenCorrections={onOpenCorrections} uploadProps={uploadProps} canEdit={data.can_edit} tiers={tiers} onTiers={setTiers}
              />
            )}
            {data && currentTab === 'claims' && claimPanel()}
          </div>
          {data && currentTab === 'claims' && claims.length > 0 && (
            <>
              <div className="cc-bar cc-footer" style={{ borderTop: '1px solid var(--color-border)', borderBottom: 0, flexWrap: 'wrap' }}>
                <button type="button" className="cc-button" disabled={!shown.length || position === 0} onClick={() => step(-1)}>Previous</button>
                <span className="cc-small" style={{ minWidth: 72, textAlign: 'center' }}>{position >= 0 ? `${position + 1} of ${shown.length}` : `${shown.length} claims`}</span>
                <button type="button" className="cc-button" disabled={!shown.length || position === shown.length - 1} onClick={() => step(1)}>Next</button>
                <span className="cc-grow" />
                <span className="cc-small cc-secondary">{`${reviewedCount} of ${claims.length} reviewed`}</span>
                <button type="button" className="cc-button" disabled={!markable || saving} aria-pressed={markable && isReviewed(reviews, selected.id)} onClick={toggleReview}>
                  {markable && isReviewed(reviews, selected.id) ? 'Reviewed' : 'Mark as reviewed'}
                </button>
              </div>
              {run.counts?.checked > 0 && (
                <details className="cc-small cc-secondary cc-notice">
                  <summary>{data.vocabulary.notice_short}</summary>
                  <p>{data.vocabulary.notice} {data.vocabulary.help_support}</p>
                </details>
              )}
            </>
          )}
        </section>
      </div>

      {help && (
        <div className="cc-menu-panel" role="region" aria-label="Shortcuts" style={{ position: 'fixed', top: 52, right: 12, width: 320, maxHeight: 'calc(100vh - 80px)' }}>
          <dl style={{ display: 'grid', gridTemplateColumns: 'auto 1fr', gap: '6px 12px', margin: 6 }}>
            {SHORTCUTS.map(([key, label]) => [<dt key={key} className="cc-kbd">{key}</dt>, <dd key={label} style={{ margin: 0 }}>{label}</dd>])}
          </dl>
          <label className="cc-option">
            <input type="checkbox" checked={singleKeys} onChange={(event) => { setSingleKeys(event.target.checked); savePreference('single-keys', event.target.checked) }} />
            Single-key shortcuts
          </label>
        </div>
      )}
      <div className="cc-sr" role="status" aria-live="polite">
        {notice}
        {selected && view === 'evidence' ? ` ${SHORT_LABELS[verdictOf(selected)]}. ${selected.text}` : ''}
      </div>
    </div>
  )
}
