/** The steps tried for one paper, in order, as the core worded them. */
export default function RetrievalTrace({ trace, supplements = [], warnings = [], notice = '' }) {
  return (
    <div className="space-y-3 text-sm" style={{ color: 'var(--color-text-primary)' }}>
      <ol className="space-y-1">
        {trace.map((step, index) => (
          <li key={`${step.step}-${index}`} className="flex gap-2">
            <span className="tabular-nums" style={{ color: 'var(--color-text-secondary)', minWidth: 22 }}>{index + 1}.</span>
            <span className="min-w-0">
              <strong className="font-medium">{step.source}:</strong> {step.message}
              {step.url && (
                <a href={step.url} target="_blank" rel="noopener noreferrer" className="block text-xs truncate underline"
                  style={{ color: 'var(--color-text-secondary)' }}>
                  {step.url}
                </a>
              )}
            </span>
          </li>
        ))}
      </ol>
      {supplements.length > 0 && (
        <div>
          <h4 className="text-xs font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>Supplementary files listed by the article</h4>
          <ul className="space-y-0.5">
            {supplements.map((item) => (
              <li key={item.name}>{item.name}: {item.status === 'fetched' ? 'read' : 'not read'}{item.reason ? ` (${item.reason})` : ''}</li>
            ))}
          </ul>
        </div>
      )}
      {[...warnings, notice].filter(Boolean).map((text) => (
        <p key={text} className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>{text}</p>
      ))}
    </div>
  )
}
