import { formatCount, formatInterval, formatPercent } from './format'
import { Card, SectionTitle, Stat } from './ui'

function Metric({ label, metric }) {
  const value = metric?.value
  const [low, high] = metric?.ci95 || []
  return (
    <div className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
      <span>{label}: </span>
      <span className="font-semibold" style={{ color: 'var(--color-text-primary)' }}>
        {formatPercent(value)}
      </span>
      {value !== null && value !== undefined && (
        <span> (95% CI {formatInterval(low, high)}, n={metric.n})</span>
      )}
    </div>
  )
}

function ConfusionMatrix({ rule }) {
  const cell = (value, tone) => (
    <td className="text-center py-1 px-2 font-semibold" style={{ color: tone || 'var(--color-text-primary)' }}>
      {formatCount(value)}
    </td>
  )
  return (
    <table className="text-xs" aria-label="Confusion matrix">
      <thead>
        <tr style={{ color: 'var(--color-text-secondary)' }}>
          <th />
          <th className="px-2 py-1">Flagged</th>
          <th className="px-2 py-1">Not flagged</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <th className="text-left pr-2 py-1" style={{ color: 'var(--color-text-secondary)' }}>Fabricated</th>
          {cell(rule.tp, 'var(--color-success)')}
          {cell(rule.fn, 'var(--color-error)')}
        </tr>
        <tr>
          <th className="text-left pr-2 py-1" style={{ color: 'var(--color-text-secondary)' }}>Valid</th>
          {cell(rule.fp, 'var(--color-error)')}
          {cell(rule.tn, 'var(--color-success)')}
        </tr>
      </tbody>
    </table>
  )
}

/** Confusion matrix + precision/recall/FPR per rule, per-group breakdown, exclusions. */
export default function BenchmarkResults({ summary }) {
  if (!summary) return null
  const rules = Object.entries(summary.rules || {})
  const groups = Array.from(
    new Set(rules.flatMap(([, rule]) => Object.keys(rule.flagged_by_group || {}))),
  ).sort()
  const failures = Object.entries(summary.source_failures || {})

  return (
    <div className="space-y-4" data-testid="benchmark-results">
      <Card>
        <SectionTitle>Overview</SectionTitle>
        {summary.cancelled && (
          <p className="text-xs" style={{ color: 'var(--color-warning)' }}>
            Stopped early: {formatCount(summary.total)} of {formatCount(summary.planned)} references scored so far.
          </p>
        )}
        <div className="grid gap-2 grid-cols-2 sm:grid-cols-4">
          <Stat label="References" value={formatCount(summary.total)}
            sub={`${formatCount(summary.labels?.fabricated)} fabricated · ${formatCount(summary.labels?.valid)} valid`} />
          <Stat label="Scored" value={formatCount(summary.scored)} />
          <Stat label="Indeterminate" value={formatCount(summary.indeterminate)}
            sub={`max failed sources: ${summary.max_failed_sources ?? 0}`} tone="var(--color-warning)" />
          <Stat label="Extraction failed" value={formatCount(summary.extraction_failed)} />
        </div>
        <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
          Indeterminate references (a source failed) and references whose text could not be parsed are left out of
          the metrics. Excluded fabricated/valid: indeterminate {formatCount(summary.excluded_by_label?.indeterminate?.fabricated)}/
          {formatCount(summary.excluded_by_label?.indeterminate?.valid)}, extraction failed{' '}
          {formatCount(summary.excluded_by_label?.extraction_failed?.fabricated)}/
          {formatCount(summary.excluded_by_label?.extraction_failed?.valid)}.
        </p>
        {failures.length > 0 && (
          <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
            Source failures: {failures.map(([name, count]) => `${name} (${count})`).join(', ')}
          </p>
        )}
      </Card>

      <div className="grid gap-3 md:grid-cols-3">
        {rules.map(([name, rule]) => (
          <Card key={name}>
            <SectionTitle>Rule: {name}</SectionTitle>
            {rule.description && (
              <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
                {rule.description}
              </p>
            )}
            <ConfusionMatrix rule={rule} />
            <Metric label="Precision" metric={rule.precision} />
            <Metric label="Recall" metric={rule.recall} />
            <Metric label="False-positive rate" metric={rule.false_positive_rate} />
          </Card>
        ))}
      </div>

      {groups.length > 0 && (
        <Card>
          <SectionTitle>By group (flagged / n)</SectionTitle>
          <table className="w-full text-xs">
            <thead>
              <tr style={{ color: 'var(--color-text-secondary)' }}>
                <th className="text-left py-1">Group</th>
                {rules.map(([name]) => (
                  <th key={name} className="text-right py-1">
                    {name}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody style={{ color: 'var(--color-text-primary)' }}>
              {groups.map((group) => (
                <tr key={group}>
                  <td className="py-1">{group}</td>
                  {rules.map(([name, rule]) => {
                    const entry = rule.flagged_by_group?.[group]
                    return (
                      <td key={name} className="text-right">
                        {entry ? `${entry.flagged} / ${entry.n} (${formatPercent(entry.n ? entry.flagged / entry.n : null, 0)})` : '—'}
                      </td>
                    )
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
      )}
    </div>
  )
}
