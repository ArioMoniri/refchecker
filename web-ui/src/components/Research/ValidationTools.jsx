import { useRef, useState } from 'react'
import Button from '../common/Button'
import { makeValidationSample, scoreRunValidation, scoreValidationUpload } from '../../utils/api'
import { apiError, formatCount, formatInterval, formatPercent, formatStat } from './format'
import { Card, ErrorText, Field, SectionTitle, Stat } from './ui'
import { inputClass, inputStyle } from './requests'

const MAX_SHEETS = 10

/** "Make validation sheet": the same as --validation-sample N on a finished export. */
export function MakeValidationSheet({ run, onDone, disabled }) {
  const [n, setN] = useState(200)
  const [fraction, setFraction] = useState(0.5)
  const [seed, setSeed] = useState(run?.options?.seed ?? 0)
  const [strata, setStrata] = useState('')
  const [by, setBy] = useState('')
  const [maskCitingPaper, setMaskCitingPaper] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  const submit = async () => {
    const size = Number(n)
    const share = Number(fraction)
    if (!(size > 0)) return setError('N must be a positive number')
    if (!(share >= 0 && share <= 1)) return setError('Flagged fraction must be between 0 and 1')
    setBusy(true)
    setError(null)
    try {
      const res = await makeValidationSample(run.run_id, {
        n: size, flaggedFraction: share, seed: Number(seed) || 0,
        strata: strata.trim() || null, by: by.trim() || null, maskCitingPaper,
      })
      onDone?.(res.data)
    } catch (e) {
      setError(apiError(e, 'Could not make the validation sheet'))
    } finally {
      setBusy(false)
    }
  }

  const frame = run?.validation?.frame
  return (
    <Card>
      <SectionTitle>Make validation sheet</SectionTitle>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        A blinded rater sheet of N references (flagged and unflagged) and a key file. Raters fill in the sheet
        without seeing which references were flagged.
      </p>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field label="N references" htmlFor="validation-n">
          <input id="validation-n" type="number" min={1} className={inputClass} style={inputStyle}
            value={n} onChange={(e) => setN(e.target.value)} />
        </Field>
        <Field label="Flagged fraction" htmlFor="validation-fraction">
          <input id="validation-fraction" type="number" min={0} max={1} step={0.05} className={inputClass}
            style={inputStyle} value={fraction} onChange={(e) => setFraction(e.target.value)} />
        </Field>
        <Field label="Seed" htmlFor="validation-seed">
          <input id="validation-seed" type="number" className={inputClass} style={inputStyle}
            value={seed} onChange={(e) => setSeed(e.target.value)} />
        </Field>
      </div>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field label="Strata (optional)" htmlFor="validation-strata"
          hint="flagged, indeterminate, metadata_discrepancy, unflagged_verified; counts as flagged=100,... Empty: flagged and unflagged verified.">
          <input id="validation-strata" className={inputClass} style={inputStyle} value={strata}
            onChange={(e) => setStrata(e.target.value)} placeholder="flagged,unflagged_verified" />
        </Field>
        <Field label="Split strata by column (optional)" htmlFor="validation-by"
          hint="For example paper_year, or a paper-list column such as period. Inclusion probabilities are recorded per cell.">
          <input id="validation-by" className={inputClass} style={inputStyle} value={by}
            onChange={(e) => setBy(e.target.value)} placeholder="paper_year" />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-sm" htmlFor="validation-mask">
        <input id="validation-mask" type="checkbox" checked={maskCitingPaper}
          onChange={(e) => setMaskCitingPaper(e.target.checked)} />
        Hide the citing paper on the sheet (raters cannot tell its year or period)
      </label>
      <ErrorText>{error}</ErrorText>
      <div className="flex items-center gap-3">
        <Button size="sm" onClick={submit} loading={busy} disabled={disabled}>
          Make validation sheet
        </Button>
        {frame && (
          <span className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
            Last sheet: {Object.entries(frame.sampled || {}).map(([name, count]) => `${formatCount(count)} ${name.replace(/_/g, ' ')}`).join(' + ')}
          </span>
        )}
      </div>
    </Card>
  )
}

/**
 * "Score rater sheets": the same as --validation-score KEY SHEET [SHEET ...].
 * With a run, its own key is used unless another key is uploaded.
 */
export function ScoreRaterSheets({ runId = null, hasKey = false, showResult = true, onScored }) {
  const [key, setKey] = useState(null)
  const [sheets, setSheets] = useState([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const [result, setResult] = useState(null)
  const keyInput = useRef(null)
  const sheetInput = useRef(null)

  const addSheets = (event) => {
    const chosen = Array.from(event.target.files || [])
    event.target.value = ''
    const bad = chosen.find((f) => !f.name.toLowerCase().endsWith('.csv'))
    if (bad) return setError(`${bad.name} is not a CSV rater sheet`)
    setError(null)
    setSheets((prev) => [...prev, ...chosen].slice(0, MAX_SHEETS))
  }

  const chooseKey = (event) => {
    const chosen = event.target.files?.[0]
    event.target.value = ''
    if (!chosen) return
    if (!chosen.name.toLowerCase().endsWith('.json')) return setError('The key must be the .validation_key.json file')
    setError(null)
    setKey(chosen)
  }

  const needsKey = !runId || !hasKey
  const submit = async () => {
    if (sheets.length === 0) return setError('Add at least one completed rater sheet')
    if (needsKey && !key) return setError('Upload the validation key (.validation_key.json)')
    setBusy(true)
    setError(null)
    try {
      const formData = new FormData()
      if (key) formData.append('key', key)
      sheets.forEach((sheet) => formData.append('sheets', sheet))
      const res = runId ? await scoreRunValidation(runId, formData) : await scoreValidationUpload(formData)
      setResult(res.data.result)
      onScored?.(res.data.result)
    } catch (e) {
      setError(apiError(e, 'Could not score the sheets'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card>
      <SectionTitle>Score rater sheets</SectionTitle>
      <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
        Upload completed rater sheets{needsKey ? ' and the key file' : ''}. Reports flag precision and the
        false-omission rate with Wilson 95% intervals, and Cohen&apos;s or Fleiss&apos; kappa for two or more raters.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <input ref={keyInput} type="file" accept=".json" className="hidden" onChange={chooseKey}
          data-testid="validation-key-input" />
        <input ref={sheetInput} type="file" accept=".csv" multiple className="hidden" onChange={addSheets}
          data-testid="validation-sheets-input" />
        <Button variant="outline" size="sm" onClick={() => keyInput.current?.click()} disabled={busy}>
          {key ? `Key: ${key.name}` : needsKey ? 'Choose key file' : 'Use a different key'}
        </Button>
        <Button variant="outline" size="sm" onClick={() => sheetInput.current?.click()} disabled={busy}>
          Add rater sheets
        </Button>
        {sheets.length > 0 && (
          <Button variant="ghost" size="sm" onClick={() => setSheets([])} disabled={busy}>
            Clear
          </Button>
        )}
      </div>
      {sheets.length > 0 && (
        <ul className="text-xs list-disc pl-5" style={{ color: 'var(--color-text-secondary)' }}>
          {sheets.map((sheet, index) => (
            <li key={`${sheet.name}-${index}`}>
              Rater {index + 1}: {sheet.name}
            </li>
          ))}
        </ul>
      )}
      <ErrorText>{error}</ErrorText>
      <Button size="sm" onClick={submit} loading={busy} disabled={sheets.length === 0}>
        Score sheets
      </Button>
      {showResult && result && <ValidationScore result={result} />}
    </Card>
  )
}

function ProportionStat({ label, value }) {
  if (!value || value.estimate === null || value.estimate === undefined) {
    return <Stat label={label} value="—" sub="no decisive ratings" />
  }
  return (
    <Stat
      label={label}
      value={formatPercent(value.estimate)}
      sub={`${value.numerator}/${value.denominator} · Wilson 95% ${formatInterval(value.wilson_95_low, value.wilson_95_high)}`}
    />
  )
}

/** The scored result of --validation-score. */
export function ValidationScore({ result }) {
  if (!result) return null
  const agreement = result.agreement || {}
  const estimate = result.population_estimate
  const byBasis = Object.entries(result.flag_precision_by_basis || {})
  return (
    <div className="space-y-3" data-testid="validation-score">
      <div className="grid gap-2 sm:grid-cols-2">
        <ProportionStat label="Flag precision (flagged judged fabricated)" value={result.flag_precision} />
        <ProportionStat label="False-omission rate (unflagged judged fabricated)" value={result.false_omission_rate_unflagged} />
      </div>
      <div className="grid gap-2 sm:grid-cols-4">
        <Stat label="Raters" value={formatCount(agreement.raters)} />
        <Stat label="Agreement" value={agreement.percent_agreement === undefined ? '—' : formatPercent(agreement.percent_agreement)} />
        <Stat label="Cohen's kappa" value={formatStat(agreement.cohen_kappa)} sub={agreement.raters === 2 ? null : 'two raters only'} />
        <Stat label="Fleiss' kappa" value={formatStat(agreement.fleiss_kappa)} sub={agreement.raters >= 2 ? null : 'needs two or more raters'} />
      </div>
      <p className="text-xs" style={{ color: 'var(--color-text-muted)' }}>
        Rated: {formatCount(result.rated?.flagged)} flagged, {formatCount(result.rated?.unflagged_verified)} unflagged ·
        unsure: {formatCount(result.unsure?.flagged)} flagged, {formatCount(result.unsure?.unflagged_verified)} unflagged.
        {' '}{result.consensus_rule}
      </p>
      {byBasis.length > 0 && (
        <table className="w-full text-xs">
          <thead>
            <tr style={{ color: 'var(--color-text-secondary)' }}>
              <th className="text-left py-1">Flag basis</th>
              <th className="text-right py-1">Precision</th>
              <th className="text-right py-1">Wilson 95%</th>
              <th className="text-right py-1">n</th>
            </tr>
          </thead>
          <tbody style={{ color: 'var(--color-text-primary)' }}>
            {byBasis.map(([basis, value]) => (
              <tr key={basis || 'unspecified'}>
                <td className="py-1">{basis || 'unspecified'}</td>
                <td className="text-right">{formatPercent(value.estimate)}</td>
                <td className="text-right">{formatInterval(value.wilson_95_low, value.wilson_95_high)}</td>
                <td className="text-right">{value.denominator}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {estimate && (
        <p className="text-xs" style={{ color: 'var(--color-text-secondary)' }}>
          Stratum-weighted estimate: {estimate.estimated_non_locatable_references ?? estimate.estimated_fabricated_references}{' '}
          non-locatable of {formatCount(estimate.population_checked)} checked references
          ({formatPercent(estimate.estimated_rate, 2)}).{' '}
          {estimate.bounds && (
            <>
              With unsure ratings counted as existing / as non-locatable: {estimate.bounds.unsure_as_existing} to{' '}
              {estimate.bounds.unsure_as_non_locatable} ({formatPercent(estimate.bounds.rate_unsure_as_existing, 2)} to{' '}
              {formatPercent(estimate.bounds.rate_unsure_as_non_locatable, 2)}).{' '}
            </>
          )}
          {estimate.note}
        </p>
      )}
    </div>
  )
}
