import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { fetchReferenceLibraryGraph } from '../../utils/api'
import { logger } from '../../utils/logger'
import { openExternal, isTauri } from '../../utils/tauriBridge'
import FullscreenPanel from '../common/FullscreenPanel'
import SegmentedControl from '../common/SegmentedControl'
import { useVerdictPaint } from '../../hooks/useVerdictPaint'
import { VERDICTS, getVerdict, verdictKey } from '../../utils/verdicts'
import GraphLegend from '../common/GraphLegend'
import { isHollowMark, nodePath } from '../../utils/graphMarks'

// 3D force graph is heavy (three.js); lazy-load so it never touches the
// initial bundle — only paid when the user opens the library graph.
const ForceGraph3D = lazy(() => import('react-force-graph-3d'))

const LEGEND = ['verified', 'warning', 'error', 'unverified', 'hallucination']
const STATUS_ORDER = { verified: 0, warning: 1, error: 2, hallucinated: 3, unverified: 4 }
const _linkEnd = (v) => (v && typeof v === 'object' ? v.id : v)

/**
 * 2D radial / chord view of the same library graph. Nodes are placed on a
 * circle (grouped by status, then by times-seen), edges drawn as Bézier chords
 * curving through the centre. Pure SVG, no graph engine, no new dependency.
 * Hovering a node spotlights its chords; clicking opens the same detail card.
 */
function RadialChordGraph({ data, width, height, onNodeClick }) {
  const [hover, setHover] = useState(null)
  // Clicking a node PINS its connections (common articles stay spotlighted)
  // until you click empty space or another node. Hover still previews.
  const [pinned, setPinned] = useState(null)
  const layout = useMemo(() => {
    const nodes = data?.nodes || []
    const w = Math.max(320, width), h = Math.max(320, height)
    const cx = w / 2, cy = h / 2
    const R = Math.max(80, Math.min(w, h) / 2 - 90)
    const ordered = [...nodes].sort((a, b) =>
      (STATUS_ORDER[a.status] ?? 9) - (STATUS_ORDER[b.status] ?? 9) || (b.times_seen || 0) - (a.times_seen || 0))
    const pos = {}
    const n = ordered.length || 1
    ordered.forEach((node, i) => {
      const ang = (i / n) * 2 * Math.PI - Math.PI / 2
      pos[node.id] = { x: cx + R * Math.cos(ang), y: cy + R * Math.sin(ang), ang, node }
    })
    const ids = new Set(nodes.map((nd) => nd.id))
    const links = (data?.links || [])
      .map((l) => ({ s: _linkEnd(l.source), t: _linkEnd(l.target), weight: l.weight || 1 }))
      .filter((l) => ids.has(l.s) && ids.has(l.t) && l.s !== l.t)
    return { ordered, pos, links, cx, cy, w, h }
  }, [data, width, height])

  const { ordered, pos, links, cx, cy, w, h } = layout
  const chord = (a, b) => `M${a.x.toFixed(1)},${a.y.toFixed(1)} Q${cx.toFixed(1)},${cy.toFixed(1)} ${b.x.toFixed(1)},${b.y.toFixed(1)}`
  const focus = pinned || hover // pinned wins; hover previews when nothing pinned
  const infoId = hover || pinned // info panel follows the cursor, falls back to the pinned node

  return (
    <svg width={w} height={h} style={{ display: 'block' }}
      onClick={(e) => { if (e.target === e.currentTarget) setPinned(null) }}>
      {/* Background catcher: click empty space to clear the pinned node. */}
      <rect x={0} y={0} width={w} height={h} fill="transparent" onClick={() => setPinned(null)} />
      <g>
        {links.map((l, i) => {
          const a = pos[l.s], b = pos[l.t]
          if (!a || !b) return null
          const active = focus && (l.s === focus || l.t === focus)
          return (
            <path key={i} d={chord(a, b)} fill="none" pointerEvents="none"
              stroke={active ? 'var(--color-accent)' : 'rgba(140,140,160,0.18)'}
              strokeWidth={active ? 1.7 : Math.min(1.5, l.weight * 0.5)}
              opacity={focus && !active ? 0.05 : 1} />
          )
        })}
      </g>
      <g>
        {ordered.map((node) => {
          const p = pos[node.id]
          if (!p) return null
          const r = Math.sqrt(Math.max(1, node.times_seen || 1)) * 1.7 + 2.5
          const connected = links.some((l) => (l.s === focus && l.t === node.id) || (l.t === focus && l.s === node.id))
          const dim = focus && focus !== node.id && !connected
          const isPinned = pinned === node.id
          return (
            <path key={node.id} data-node={verdictKey(node.status)} d={nodePath(node.status, p.x, p.y, isPinned ? r + 1.5 : r)}
              fill={isHollowMark(node.status) ? 'var(--color-bg-primary)' : getVerdict(node.status).color}
              opacity={dim ? 0.2 : 1}
              stroke={focus === node.id ? 'var(--color-text-primary)' : getVerdict(node.status).color}
              strokeWidth={focus === node.id ? 2 : 1.5}
              style={{ cursor: 'pointer' }}
              onMouseEnter={() => setHover(node.id)}
              onMouseLeave={() => setHover((hh) => (hh === node.id ? null : hh))}
              onClick={(e) => { e.stopPropagation(); setPinned((pp) => (pp === node.id ? null : node.id)); onNodeClick(node) }}>
              <title>{`${node.label}${node.year ? ` (${node.year})` : ''} — seen ${node.times_seen}×, ${getVerdict(node.status).label}`}</title>
            </path>
          )
        })}
      </g>
      {focus && pos[focus] && (
        <g pointerEvents="none">
          <text x={pos[focus].x} y={pos[focus].y - 10} textAnchor="middle"
            fontSize="11" fill="var(--color-text-primary)"
            style={{ paintOrder: 'stroke', stroke: 'var(--color-bg-primary)', strokeWidth: 3 }}>
            {(pos[focus].node.label || '').slice(0, 48)}
          </text>
        </g>
      )}
      {/* Article info panel — shows on hover, and stays on the pinned node.
          Top-left so it never collides with the legend / pinned hint.
          R32 (R1): the panel as a whole stays click-through (pointerEvents
          none) so it never steals hover from the nodes beneath it, but the
          identifier line re-enables pointer events and renders the DOI / arXiv
          id as a real <a> link (routed through openExternal inside Tauri, where
          target="_blank" no-ops). Real-data gated — only when the node actually
          carries a DOI / arXiv id. */}
      {infoId && pos[infoId] && (() => {
        const nd = pos[infoId].node
        const identHref = nd.doi
          ? `https://doi.org/${String(nd.doi).replace(/^https?:\/\/(dx\.)?doi\.org\//i, '')}`
          : (nd.arxiv_id ? `https://arxiv.org/abs/${nd.arxiv_id}` : null)
        const identLabel = nd.doi ? `DOI: ${nd.doi}` : (nd.arxiv_id ? `arXiv: ${nd.arxiv_id}` : '')
        return (
          <foreignObject x={10} y={10} width={Math.min(330, w - 20)} height={108} pointerEvents="none">
            <div xmlns="http://www.w3.org/1999/xhtml" style={{
              padding: '8px 10px', borderRadius: 8, fontSize: 12, lineHeight: 1.4,
              background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)',
              color: 'var(--color-text-primary)', boxShadow: 'var(--shadow-float)' }}>
              <div style={{ fontWeight: 500, marginBottom: 2, display: '-webkit-box',
                WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' }}>{nd.label}</div>
              <div style={{ color: 'var(--color-text-muted)', fontSize: 11 }}>
                {(nd.venue || 'No venue on record')}{nd.year ? ` · ${nd.year}` : ''} · seen {nd.times_seen}× · {getVerdict(nd.status).label}
              </div>
              {identHref && (
                <div style={{ fontSize: 11, marginTop: 2,
                  overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                  <a
                    href={identHref}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={`Open ${identHref}`}
                    style={{ color: 'var(--color-accent)', textDecoration: 'underline',
                      pointerEvents: 'auto', cursor: 'pointer' }}
                    onClick={(e) => { e.stopPropagation(); if (isTauri()) { e.preventDefault(); openExternal(identHref) } }}
                  >
                    {identLabel}
                  </a>
                </div>
              )}
            </div>
          </foreignObject>
        )
      })()}
      {pinned && (
        <text x={10} y={h - 10} fontSize="11" fill="var(--color-text-muted)" pointerEvents="none">
          Pinned · click empty space to reset
        </text>
      )}
    </svg>
  )
}

/**
 * Obsidian-style 3D graph of the entire Seen References library.
 * Nodes = deduped references (size ∝ times_seen, colour by status); edges =
 * shared authors / venue. Opened as a fullscreen overlay from the Seen Refs tab.
 */
export default function GraphLibraryView({ onClose }) {
  const containerRef = useRef(null)
  const fgRef = useRef(null)
  const paint = useVerdictPaint()
  const [dims, setDims] = useState({ w: 800, h: 600 })
  const [data, setData] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [minSeen, setMinSeen] = useState(1)
  const [edgeStrategy, setEdgeStrategy] = useState('shared-authors')
  const [selected, setSelected] = useState(null)
  const [viewMode, setViewMode] = useState('3d') // '3d' | 'radial'

  useEffect(() => {
    const el = containerRef.current
    if (!el) return undefined
    const update = () => setDims({ w: el.clientWidth, h: el.clientHeight })
    update()
    const ro = new ResizeObserver(update)
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    fetchReferenceLibraryGraph({ limit: 500, min_times_seen: minSeen, edge_strategy: edgeStrategy })
      .then((res) => {
        if (cancelled) return
        const d = res?.data || { nodes: [], links: [], meta: {} }
        setData({
          nodes: d.nodes || [],
          links: d.links || [],
          meta: d.meta || {},
        })
      })
      .catch((e) => {
        if (cancelled) return
        logger.error?.('GraphLibrary', 'fetch failed', e)
        setError(e?.response?.data?.detail || e?.message || 'Could not load the library graph.')
      })
      .finally(() => { if (!cancelled) setLoading(false) })
    return () => { cancelled = true }
  }, [minSeen, edgeStrategy])

  const graphData = useMemo(() => data || { nodes: [], links: [] }, [data])
  const nodeVal = (n) => Math.sqrt(Math.max(1, n.times_seen || 1)) * 2 + 2

  // Neighbour index for click-to-spotlight: clicking a node keeps its links and
  // co-seen neighbours highlighted (in 3D, mirroring the radial pin) until you
  // click empty space or another node.
  const neighborIndex = useMemo(() => {
    const nodes = new Map(); const linksByNode = new Map()
    for (const n of graphData.nodes) { nodes.set(n.id, new Set()); linksByNode.set(n.id, new Set()) }
    for (const l of (graphData.links || [])) {
      const s = _linkEnd(l.source), t = _linkEnd(l.target)
      if (nodes.has(s) && nodes.has(t)) {
        nodes.get(s).add(t); nodes.get(t).add(s)
        linksByNode.get(s).add(l); linksByNode.get(t).add(l)
      }
    }
    return { nodes, linksByNode }
  }, [graphData])

  const [hl, setHl] = useState({ id: null, nodes: new Set(), links: new Set() })
  useEffect(() => { setHl({ id: null, nodes: new Set(), links: new Set() }) }, [graphData])

  const focusNode = (n) => {
    setSelected(n)
    setHl((prev) => {
      if (prev.id === n.id) return { id: null, nodes: new Set(), links: new Set() }
      const nb = neighborIndex.nodes.get(n.id) || new Set()
      return { id: n.id, nodes: new Set([n.id, ...nb]), links: neighborIndex.linksByNode.get(n.id) || new Set() }
    })
    const fg = fgRef.current
    if (fg && typeof n.x === 'number') {
      const d = 110
      const r = 1 + d / Math.max(1, Math.hypot(n.x, n.y, n.z || 0))
      try { fg.cameraPosition({ x: n.x * r, y: n.y * r, z: (n.z || 0) * r }, n, 1000) } catch { /* no-op */ }
    }
  }
  const clearFocus = () => { setHl({ id: null, nodes: new Set(), links: new Set() }); setSelected(null) }

  // R38 (I2) — bring the library 3D graph up to the Explore-graph polish:
  // tune the d3-force engine once the graph mounts AND whenever the data
  // changes (charge repulsion + link distance so the library doesn't pile up
  // into a tight ball), then re-energise the layout so the new forces take
  // effect without a manual recreate. Mirrors ExploreGraphView.
  useEffect(() => {
    if (viewMode !== '3d') return
    const fg = fgRef.current
    if (!fg || graphData.nodes.length <= 1) return
    fg.d3Force('charge')?.strength(-220).distanceMax(800)
    fg.d3Force('link')?.distance(70).strength(0.18)
    fg.d3ReheatSimulation?.()
  }, [graphData, viewMode])

  // Auto-frame the whole graph once it settles so the user never lands on an
  // empty / off-screen scene (Explore parity).
  const handleEngineStop = useCallback(() => {
    fgRef.current?.zoomToFit?.(500, 80)
  }, [])

  // Pin on drag end (Obsidian behaviour): while dragging react-force-graph
  // already fixes the node; on release we PERSIST that position by writing
  // fx/fy/fz so the node stays exactly where the user parked it instead of
  // springing back.
  const handleNodeDragEnd = useCallback((node) => {
    if (!node) return
    node.fx = node.x
    node.fy = node.y
    node.fz = node.z
  }, [])

  // Obsidian-style bloom/glow on the 3D scene (lazy — three stays out of the
  // initial bundle). Retries until the post-processing composer is ready, and
  // degrades silently if the bloom pass is unavailable.
  useEffect(() => {
    if (viewMode !== '3d' || !graphData.nodes.length) return undefined
    let cancelled = false; let tries = 0
    const add = async () => {
      if (cancelled) return
      const fg = fgRef.current
      const composer = fg && fg.postProcessingComposer && fg.postProcessingComposer()
      if (!composer) { if (tries++ < 25) setTimeout(add, 200); return }
      if (composer.__bloomAdded) return
      try {
        const mod = await import('three/examples/jsm/postprocessing/UnrealBloomPass.js')
        if (cancelled) return
        const bloom = new mod.UnrealBloomPass()
        // Subtle glow, not a blinding flare: lower strength + higher threshold
        // so only the brightest nodes bloom (was 1.1/0.55/0.08 — too shiny).
        bloom.strength = 0.55; bloom.radius = 0.4; bloom.threshold = 0.2
        composer.addPass(bloom); composer.__bloomAdded = true
      } catch (e) { logger.error?.('GraphLibrary', 'bloom unavailable', e) }
    }
    add()
    return () => { cancelled = true }
  }, [viewMode, graphData])

  const meta = data?.meta || {}

  return (
    <FullscreenPanel
      label="Seen references graph"
      onClose={onClose}
      toolbar={(
        <>
        <div className="flex items-center gap-3">
          <h2 className="rc-section-title">Seen references, {viewMode === 'radial' ? 'radial graph' : '3D graph'}</h2>
          <SegmentedControl size="sm" aria-label="Graph type" value={viewMode} onValueChange={setViewMode}
            items={[{ value: '3d', label: '3D' }, { value: 'radial', label: 'Radial' }]} />
          {data && (
            <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
              {meta.shown_refs} of {meta.total_refs} refs · {meta.total_edges} links
              {meta.culled_edges ? ` · ${meta.culled_edges} weak links hidden` : ''}
            </span>
          )}
        </div>
        <div className="flex items-center gap-2 text-xs">
          <label htmlFor="graph-edges" className="rc-label">Edges</label>
          <select
            id="graph-edges"
            value={edgeStrategy}
            onChange={(e) => setEdgeStrategy(e.target.value)}
            className="rc-select rc-select-sm"
          >
            <option value="shared-authors">Shared authors</option>
            <option value="shared-venue">Shared venue</option>
            <option value="both">Both</option>
          </select>
          <label htmlFor="graph-min-seen" className="rc-label" title="Only show references seen at least N times">Min seen</label>
          <select
            id="graph-min-seen"
            value={minSeen}
            onChange={(e) => setMinSeen(Number(e.target.value))}
            className="rc-select rc-select-sm"
          >
            {[1, 2, 3, 5].map((n) => <option key={n} value={n}>{n}+</option>)}
          </select>
          <button
            type="button"
            onClick={onClose}
            className="rc-btn rc-btn-form rc-btn-outline rc-control"
          >
            Close
          </button>
        </div>
        </>
      )}
    >
      {/* Graph canvas */}
      <div ref={containerRef} className="absolute inset-0" style={{ paddingTop: 52 }}>
        {loading && (
          <div className="w-full h-full flex items-center justify-center text-sm" style={{ color: 'var(--color-text-muted)' }}>
            Building graph…
          </div>
        )}
        {!loading && error && (
          <div className="w-full h-full flex items-center justify-center text-sm" style={{ color: 'var(--color-text-muted)' }}>{error}</div>
        )}
        {!loading && !error && graphData.nodes.length === 0 && (
          <div className="w-full h-full flex items-center justify-center text-sm text-center" style={{ color: 'var(--color-text-muted)' }}>
            No references seen yet (or none meet the “min seen” filter).
          </div>
        )}
        {!loading && !error && graphData.nodes.length > 0 && viewMode === 'radial' && (
          <div className="w-full h-full flex items-center justify-center">
            <RadialChordGraph data={graphData} width={dims.w} height={dims.h - 52} onNodeClick={setSelected} />
          </div>
        )}
        {!loading && !error && graphData.nodes.length > 0 && viewMode === '3d' && (
          <Suspense fallback={<div className="w-full h-full flex items-center justify-center text-sm" style={{ color: 'var(--color-text-muted)' }}>Loading 3D engine…</div>}>
            <ForceGraph3D
              ref={fgRef}
              width={dims.w}
              height={dims.h - 52}
              graphData={graphData}
              backgroundColor="rgba(0,0,0,0)"
              nodeId="id"
              nodeVal={nodeVal}
              nodeColor={(n) => (!hl.id || hl.nodes.has(n.id)) ? paint[verdictKey(n.status)] : 'rgba(120,124,150,0.16)'}
              nodeLabel={(n) => `${n.label}${n.year ? ` (${n.year})` : ''} — seen ${n.times_seen}×, ${getVerdict(n.status).label}`}
              nodeOpacity={0.95}
              nodeResolution={16}
              linkColor={(l) => hl.links.has(l) ? 'rgba(16,163,127,0.95)' : (hl.id ? 'rgba(140,144,170,0.05)' : 'rgba(140,144,170,0.22)')}
              linkWidth={(l) => hl.links.has(l) ? 2.4 : Math.min(1.6, (l.weight || 1) * 0.5)}
              linkOpacity={1}
              linkDirectionalParticles={(l) => hl.links.has(l) ? 4 : 0}
              linkDirectionalParticleWidth={2}
              linkDirectionalParticleSpeed={0.006}
              linkDirectionalParticleColor={() => 'rgba(16,163,127,0.95)'}
              enableNodeDrag
              onNodeDragEnd={handleNodeDragEnd}
              onNodeClick={focusNode}
              onBackgroundClick={clearFocus}
              warmupTicks={40}
              cooldownTicks={120}
              onEngineStop={handleEngineStop}
            />
          </Suspense>
        )}

        {/* Selected-node detail card */}
        {selected && (
          <div
            className="absolute bottom-4 left-4 z-20 p-3 rounded-lg text-xs"
            style={{ maxWidth: 360, background: 'var(--color-surface)', border: '1px solid var(--color-border)', color: 'var(--color-text-primary)' }}
          >
            <div style={{ fontWeight: 500, marginBottom: 4 }}>{selected.label}</div>
            <div style={{ color: 'var(--color-text-muted)' }}>
              {selected.venue || 'No venue on record'}{selected.year ? ` · ${selected.year}` : ''} · seen {selected.times_seen}× · {getVerdict(selected.status).label}
            </div>
            {(() => {
              // Real-data gated: only when the node actually carries a DOI / arXiv id.
              // Render it as a clickable link to the canonical resolver, routed
              // through openExternal so it opens the system browser inside Tauri
              // (where target="_blank" otherwise no-ops).
              if (!selected.doi && !selected.arxiv_id) return null
              const href = selected.doi
                ? `https://doi.org/${selected.doi}`
                : `https://arxiv.org/abs/${selected.arxiv_id}`
              const label = selected.doi ? `DOI: ${selected.doi}` : `arXiv: ${selected.arxiv_id}`
              return (
                <div className="mt-1">
                  <a
                    href={href}
                    target="_blank"
                    rel="noopener noreferrer"
                    title={`Open ${href}`}
                    style={{ color: 'var(--color-accent)', textDecoration: 'underline', wordBreak: 'break-all' }}
                    onClick={(e) => { if (isTauri()) { e.preventDefault(); openExternal(href) } }}
                  >
                    {label}
                  </a>
                </div>
              )
            })()}
            {hl.id && viewMode === '3d' && (
              <div className="mt-1" style={{ color: 'var(--color-text-muted)' }}>Spotlighting common links · click empty space to reset</div>
            )}
            <button type="button" onClick={clearFocus} className="rc-text-btn mt-1.5">Dismiss</button>
          </div>
        )}

        {/* Legend */}
        <div
          className="absolute bottom-4 right-4 z-20 p-2 rounded-lg text-xs flex flex-col gap-1"
          style={{ background: 'var(--color-bg-secondary)', border: '1px solid var(--color-border)', color: 'var(--color-text-muted)' }}
        >
          {viewMode === 'radial' ? <GraphLegend /> : LEGEND.map((k) => (
            <div key={k} className="flex items-center gap-1.5">
              <span style={{ width: 9, height: 9, borderRadius: 9, background: VERDICTS[k].color, display: 'inline-block' }} />
              <span>{VERDICTS[k].label}</span>
            </div>
          ))}
          <div className="mt-1" style={{ borderTop: '1px solid var(--color-border)', paddingTop: 3 }}>Node size: times seen</div>
        </div>
      </div>
    </FullscreenPanel>
  )
}
