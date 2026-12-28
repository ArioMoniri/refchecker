import { useState } from 'react'
import Button from '../common/Button'
import Modal from '../common/Modal'
import { Checkbox, ErrorText } from '../Research/ui'
import { apiError } from '../Research/format'
import { exportDataset } from '../../utils/api'
import { downloadBlob, filenameFromDisposition } from '../../utils/download'
import { plural } from './model'

export default function ExportDialog({ run, onClose }) {
  const [format, setFormat] = useState('xlsx')
  const [unverified, setUnverified] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)
  const { cells } = run.summary
  const doubtful = cells.unverified + cells.conflict
  const nothing = cells.verified === 0 && !unverified

  const download = async () => {
    setBusy(true)
    setError(null)
    try {
      const res = await exportDataset(run.run_id, format, unverified)
      downloadBlob(res.data, filenameFromDisposition(res.headers?.['content-disposition'], format === 'xlsx' ? 'dataset.xlsx' : 'dataset_csv.zip'))
      onClose()
    } catch (e) {
      setError(apiError(e, 'The export failed'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal isOpen onClose={onClose} title="Export dataset" size="lg">
      <div className="space-y-4 text-sm" style={{ color: 'var(--color-text-primary)' }}>
        <fieldset className="space-y-2">
          <legend className="text-xs font-medium mb-1" style={{ color: 'var(--color-text-secondary)' }}>Format</legend>
          {[['xlsx', 'XLSX, with values, provenance and run manifest sheets'], ['csv', 'CSV, as three files in a ZIP']].map(([value, label]) => (
            <label key={value} className="flex items-center gap-2">
              <input type="radio" name="export-format" value={value} checked={format === value} onChange={() => setFormat(value)} /> {label}
            </label>
          ))}
        </fieldset>
        <Checkbox id="export-unverified" checked={unverified} onChange={setUnverified} label="Include unverified values, each with a status column" />
        {nothing ? <p>Nothing to export: no value was found in the source.</p>
          : !unverified && doubtful > 0 && <p>{plural(doubtful, 'unverified cell')} will be blank. The provenance lists each one with its reason.</p>}
        <p style={{ color: 'var(--color-text-secondary)' }}>{run.meaning}</p>
        {run.status !== 'completed' && <p>This run is not finished. The file will say so in its manifest.</p>}
        <ErrorText>{error}</ErrorText>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={onClose}>Cancel</Button>
          <Button type="button" loading={busy} disabled={nothing} onClick={download}>Download</Button>
        </div>
      </div>
    </Modal>
  )
}
