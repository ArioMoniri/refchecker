import Icon from './Icon'

/**
 * Shared zoom + find controls for the document viewers (the AI-detection
 * flagged-text viewer and the PDF page viewer). Purely presentational: the
 * parent owns the zoom level, the find query and the match list.
 */

const stop = (e) => e.stopPropagation()

function ZoomButton({ icon, title, disabled, onClick }) {
  return (
    <button type="button" className="rc-iconbtn rc-control" disabled={disabled} onClick={onClick} title={title} aria-label={title}>
      <Icon name={icon} size={14} />
    </button>
  )
}

export function ZoomControls({ zoom, onZoomIn, onZoomOut, onReset, min = 0.5, max = 3, vertical = false, dark = false }) {
  const out = <ZoomButton icon="minus" title="Zoom out (−)" disabled={zoom <= min} onClick={onZoomOut} />
  const into = <ZoomButton icon="plus" title="Zoom in (+)" disabled={zoom >= max} onClick={onZoomIn} />
  return (
    <div className={`flex items-center gap-1 ${vertical ? 'flex-col' : ''} ${dark ? 'rc-on-dark' : ''}`} onClick={stop}>
      {vertical ? into : out}
      <button type="button" className="rc-btn rc-btn-ghost rc-control tabular-nums" style={{ minWidth: 48, padding: '0 4px' }} onClick={onReset} title="Reset zoom / fit">
        {Math.round(zoom * 100)}%
      </button>
      {vertical ? out : into}
    </div>
  )
}

export function VerticalZoomControls(props) {
  return <ZoomControls {...props} vertical />
}

export function FindBar({ value, onChange, matchCount, currentMatch, onPrev, onNext, onClose, inputRef }) {
  return (
    <div className="flex items-center gap-1" onClick={stop}>
      <input
        ref={inputRef}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') { e.preventDefault(); if (e.shiftKey) onPrev?.(); else onNext?.() }
          else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose?.() }
        }}
        placeholder="Find in document"
        aria-label="Find in document"
        className="rc-input"
        style={{ width: 170, height: 28 }}
      />
      <span className="rc-hint tabular-nums px-1" style={{ minWidth: 48, textAlign: 'right' }} aria-live="polite">
        {value ? (matchCount > 0 ? `${currentMatch + 1}/${matchCount}` : '0/0') : ''}
      </span>
      <ZoomButton icon="chevron-up" title="Previous (Shift+Enter)" disabled={!matchCount} onClick={onPrev} />
      <ZoomButton icon="chevron-down" title="Next (Enter)" disabled={!matchCount} onClick={onNext} />
      <ZoomButton icon="close" title="Close (Esc)" onClick={onClose} />
    </div>
  )
}
