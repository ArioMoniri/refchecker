import { useState } from 'react'
import { wordDiff } from '../../utils/wordDiff'
import FullTextUpload from './FullTextUpload'
import VerdictIcon from './VerdictIcon'
import { TIERS, TIER_SHAPE } from './citationCheck'

function Diff({ cited, corrected }) {
  const ops = wordDiff(cited, corrected)
  const side = (kind, Tag) => ops.filter((op) => op.type === 'eq' || op.type === kind)
    .map((op, index) => (op.type === 'eq' ? <span key={index}>{op.word}{op.sep}</span> : <Tag key={index} style={{ fontWeight: 600 }}>{op.word}{op.sep}</Tag>))
  return (
    <div className="cc-pair">
      <div><h3 className="cc-small cc-secondary">As cited</h3><p style={{ margin: 0, overflowWrap: 'anywhere' }}>{side('del', 'del')}</p></div>
      <div><h3 className="cc-small cc-secondary">Corrected</h3><p style={{ margin: 0, overflowWrap: 'anywhere' }}>{side('add', 'ins')}</p></div>
    </div>
  )
}

function Reference({ row, open, onToggle, claimCount, onShowClaims, onOpenCorrections, upload, uploadProps, canEdit }) {
  const [copied, setCopied] = useState(null)
  const suspected = row.status === 'hallucination'
  const first = row.issues.find((issue) => issue.detail)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(row.corrected.text)
      setCopied('Copied')
    } catch {
      setCopied('Could not copy. Select the text and copy it.')
    }
  }
  return (
    <li className="cc-reference" id={`cc-ref-${row.ref_id}`}>
      <button type="button" aria-expanded={open} onClick={onToggle}>
        <span style={{ paddingTop: 1 }}><VerdictIcon verdict={TIER_SHAPE[row.tier]} /></span>
        <span style={{ minWidth: 0 }}>
          <strong style={{ fontWeight: 600, fontSize: 13 }}>{suspected ? 'Likely hallucinated' : row.tier_label}</strong>
          {row.status === 'suggestion' && <span className="cc-small cc-secondary"> Suggestion available</span>}
          {row.retracted && <span className="cc-chip" style={{ marginLeft: 6 }}>Retracted</span>}
          <span className="cc-clamp">{`${row.number}. ${row.title || row.cited_text}`}</span>
          <span className="cc-small cc-secondary cc-clamp">{row.reason_text || first?.detail || (row.database ? `Matched in ${row.database}` : '')}</span>
        </span>
      </button>
      {open && (
        <div className="cc-from-above" style={{ display: 'grid', gap: 12, padding: '0 12px 14px 40px' }}>
          {row.corrected ? <Diff cited={row.corrected.cited_text} corrected={row.corrected.text} /> : <p style={{ margin: 0, overflowWrap: 'anywhere' }}>{row.cited_text}</p>}
          {row.issues.length > 0 && (
            <ul style={{ margin: 0, paddingLeft: 18 }}>
              {row.issues.map((issue, index) => (
                <li key={index} style={{ overflowWrap: 'anywhere', whiteSpace: 'pre-line' }}>
                  {issue.detail || issue.field}
                  {issue.cited && issue.found && <span className="cc-secondary">{` Cited: ${issue.cited}. Found: ${issue.found}.`}</span>}
                </li>
              ))}
            </ul>
          )}
          {row.hallucination_note && <p style={{ margin: 0 }}>{row.hallucination_note}</p>}
          {row.database && <p className="cc-small cc-secondary" style={{ margin: 0 }}>{`Compared with the record in ${row.database}.`}</p>}
          <div className="cc-actions">
            {row.corrected && <button type="button" className="cc-button" onClick={copy}>Copy corrected reference</button>}
            {row.corrected && <button type="button" className="cc-button" onClick={onOpenCorrections}>Open in Corrections</button>}
            {claimCount > 0 && <button type="button" className="cc-button" onClick={onShowClaims}>{`Show ${claimCount} ${claimCount === 1 ? 'claim' : 'claims'}`}</button>}
          </div>
          <div role="status" className="cc-small">{copied}</div>
          {canEdit && <FullTextUpload refId={row.ref_id} upload={upload} claimCount={claimCount} {...uploadProps} />}
        </div>
      )}
    </li>
  )
}

/** The existing verification result of every reference, as tiers. Likely hallucinated references come first. */
export default function ReferenceTierList({ rows, counts, claims, uploads, openId, onToggle, onShowClaims, onOpenCorrections, uploadProps, canEdit }) {
  const [tiers, setTiers] = useState([])
  const labels = Object.fromEntries(rows.map((row) => [row.tier, row.tier_label]))
  const names = { consistent: 'Consistent', minor: 'Minor inconsistency', major: 'Major inconsistency', could_not_check: 'Could not check', ...labels }
  const shown = rows
    .filter((row) => !tiers.length || tiers.includes(row.tier) || row.ref_id === openId)
    .sort((a, b) => Number(b.status === 'hallucination') - Number(a.status === 'hallucination') || a.position - b.position)
  return (
    <>
      <div className="cc-section" style={{ padding: '8px 12px' }}>
        <div className="cc-actions" role="group" aria-label="Filter references">
          {TIERS.map((tier) => (
            <button
              key={tier} type="button" className="cc-button" aria-pressed={tiers.includes(tier)}
              onClick={() => setTiers((list) => (list.includes(tier) ? list.filter((item) => item !== tier) : [...list, tier]))}
            >
              <VerdictIcon verdict={TIER_SHAPE[tier]} size={16} />{`${counts[tier]} ${names[tier].toLowerCase()}`}
            </button>
          ))}
        </div>
        <p className="cc-small cc-secondary" style={{ marginTop: 6 }}>
          {`${shown.length} of ${rows.length} references shown. Consistent means the bibliographic details match a record.`}
        </p>
      </div>
      <ul style={{ listStyle: 'none', margin: 0, padding: 0, borderTop: '1px solid var(--color-border)' }}>
        {shown.map((row) => (
          <Reference
            key={row.ref_id} row={row} open={row.ref_id === openId} onToggle={() => onToggle(row.ref_id === openId ? null : row.ref_id)}
            claimCount={claims.filter((claim) => claim.ref_id === row.ref_id).length} onShowClaims={() => onShowClaims(row.ref_id)}
            onOpenCorrections={onOpenCorrections} upload={uploads[row.ref_id]} uploadProps={uploadProps} canEdit={canEdit}
          />
        ))}
      </ul>
    </>
  )
}
