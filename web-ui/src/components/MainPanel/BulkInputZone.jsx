import { useCallback, useRef, useState } from 'react'
import { fetchOpenReviewList } from '../../utils/api'
import { MAX_BATCH } from '../../utils/bulkFiles'
import { errorText } from '../../utils/errorText'
import Notice from '../common/Notice'
import Icon from '../common/Icon'
import SegmentedControl from '../common/SegmentedControl'

/**
 * Bulk input component for multiple URLs or file uploads
 */
export default function BulkInputZone({
  bulkMode,
  setBulkMode,
  bulkUrls,
  setBulkUrls,
  bulkFiles,
  setBulkFiles,
  onAddFiles,
  messages = [],
  disabled,
}) {
  const fileInputRef = useRef(null)

  const handleFileChange = useCallback((e) => {
    onAddFiles(Array.from(e.target.files || []))
    // Without this the browser stays silent when the same file is picked again.
    e.target.value = ''
  }, [onAddFiles])

  const handleDrop = useCallback((e) => {
    e.preventDefault()
    e.stopPropagation()
    if (!disabled) onAddFiles(Array.from(e.dataTransfer?.files || []))
  }, [disabled, onAddFiles])

  const handleDragOver = useCallback((e) => {
    e.preventDefault()
    e.stopPropagation()
  }, [])

  const removeFile = useCallback((index) => {
    setBulkFiles(bulkFiles.filter((_, i) => i !== index))
  }, [bulkFiles, setBulkFiles])

  const clearAllFiles = useCallback(() => {
    setBulkFiles([])
  }, [setBulkFiles])

  const urlCount = bulkUrls.split('\n').filter(u => u.trim()).length

  // OpenReview venue scanner — wraps the CLI's --openreview flow.
  const [orVenue, setOrVenue] = useState('')
  const [orStatus, setOrStatus] = useState('accepted')
  const [orFetching, setOrFetching] = useState(false)
  const [orError, setOrError] = useState(null)
  const [orResult, setOrResult] = useState(null)
  const handleOpenReviewFetch = useCallback(async () => {
    setOrError(null); setOrResult(null)
    const venue = orVenue.trim()
    if (!venue) { setOrError('Enter a venue (e.g. iclr2024)'); return }
    setOrFetching(true)
    try {
      const res = await fetchOpenReviewList(venue, orStatus)
      const data = res.data
      const all = data.papers || []
      const limited = all.slice(0, MAX_BATCH)
      setBulkUrls(limited.join('\n'))
      setOrResult({
        count: all.length,
        used: limited.length,
        display_name: data.display_name,
      })
    } catch (e) {
      setOrError(errorText(e))
    } finally {
      setOrFetching(false)
    }
  }, [orVenue, orStatus, setBulkUrls])

  return (
    <div className="space-y-4">
      <SegmentedControl
        size="sm"
        aria-label="Bulk input type"
        value={bulkMode}
        onValueChange={setBulkMode}
        disabled={disabled}
        items={[{ value: 'urls', label: 'List of URLs' }, { value: 'files', label: 'Multiple Files / ZIP' }]}
      />

      {/* URLs input */}
      {bulkMode === 'urls' && (
        <div>
          {/* OpenReview venue scanner — replaces the textarea with the
              fetched list (capped at the batch limit). */}
          <fieldset className="mb-4">
            <legend className="rc-label mb-1">Scan an OpenReview venue</legend>
            <div className="flex gap-2 items-center flex-wrap">
              <input
                type="text"
                value={orVenue}
                onChange={(e) => setOrVenue(e.target.value)}
                placeholder="iclr2024, icml2025, aistats2025, uai2025, corl2025"
                disabled={disabled || orFetching}
                aria-label="OpenReview venue"
                className="rc-input flex-1 min-w-[180px]"
              />
              <select
                value={orStatus}
                onChange={(e) => setOrStatus(e.target.value)}
                disabled={disabled || orFetching}
                aria-label="Paper status"
                className="rc-select"
                style={{ width: 'auto' }}
              >
                <option value="accepted">accepted</option>
                <option value="submitted">submitted</option>
              </select>
              <button
                onClick={handleOpenReviewFetch}
                disabled={disabled || orFetching}
                type="button"
                className="rc-btn rc-btn-form rc-btn-secondary rc-control"
              >
                {orFetching ? 'Fetching…' : 'Fetch papers'}
              </button>
            </div>
            {orError && (
              <div className="text-xs mt-2" style={{ color: 'var(--color-error)' }}>{orError}</div>
            )}
            {orResult && (
              <div className="text-xs mt-2" style={{ color: 'var(--color-text-secondary)' }}>
                {orResult.display_name}: fetched {orResult.count} papers,
                loaded {orResult.used} into the list below
                {orResult.count > orResult.used && (
                  <> (one batch holds at most {MAX_BATCH})</>
                )}
                .
              </div>
            )}
          </fieldset>

          <textarea
            value={bulkUrls}
            onChange={(e) => setBulkUrls(e.target.value)}
            placeholder={`Enter one URL or ArXiv ID per line:\n\n2401.12345\nhttps://arxiv.org/abs/2312.00001\n2309.12345v2\n...`}
            disabled={disabled}
            rows={8}
            aria-label="Papers to check"
            className="rc-textarea resize-y font-mono"
          />
          {urlCount > 0 && (
            <p 
              className="mt-2 text-sm"
              style={{ color: 'var(--color-text-muted)' }}
            >
              {urlCount} paper{urlCount !== 1 ? 's' : ''} to check
              {urlCount > MAX_BATCH && (
                <span role="alert" style={{ color: 'var(--color-error)' }}>. One batch holds at most {MAX_BATCH}: remove {urlCount - MAX_BATCH}.</span>
              )}
            </p>
          )}
        </div>
      )}

      {/* Files input */}
      {bulkMode === 'files' && (
        <div>
          <div
            onDrop={handleDrop}
            onDragOver={handleDragOver}
            onClick={() => !disabled && fileInputRef.current?.click()}
            className="drop-zone rounded-lg p-6 text-center cursor-pointer"
            style={{ opacity: disabled ? 0.5 : 1 }}
          >
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".pdf,.txt,.tex,.latex,.bib,.bbl,.docx,.odt,.rtf,.md,.markdown,.html,.htm,.zip"
              onChange={handleFileChange}
              className="hidden"
              disabled={disabled}
            />
            <Icon name="upload" size={18} className="mx-auto mb-2" style={{ color: 'var(--color-text-secondary)' }} />
            <button type="button" className="rc-text-btn" style={{ fontSize: 14 }} disabled={disabled}>
              Drop files here or click to select
            </button>
            <p 
              className="text-sm mt-1"
              style={{ color: 'var(--color-text-muted)' }}
            >
              PDF, DOCX, ODT, RTF, TXT, TeX, BibTeX, Markdown or HTML, up to {MAX_BATCH} files of 25 MB each, or one ZIP archive
            </p>
          </div>
          {messages.length > 0 && (
            <Notice tone="warning" className="mt-3">{messages.join(' ')}</Notice>
          )}

          {/* File list */}
          {bulkFiles.length > 0 && (
            <div className="mt-3">
              <div className="flex justify-between items-center mb-2">
                <span 
                  className="text-sm font-medium"
                  style={{ color: 'var(--color-text-primary)' }}
                >
                  {bulkFiles.length} file{bulkFiles.length !== 1 ? 's' : ''} selected
                </span>
                <button
                  type="button"
                  onClick={clearAllFiles}
                  className="rc-btn rc-btn-sm rc-btn-ghost rc-control"
                >
                  Clear all
                </button>
              </div>
              <div 
                className="max-h-32 overflow-y-auto rounded border"
                style={{ 
                  borderColor: 'var(--color-border)',
                  backgroundColor: 'var(--color-bg-primary)',
                }}
              >
                {bulkFiles.map((file, index) => (
                  <div 
                    key={`${file.name}-${index}`}
                    className="flex justify-between items-center px-3 py-1.5 mr-1 text-sm border-b last:border-b-0"
                    style={{ borderColor: 'var(--color-border)' }}
                  >
                    <span 
                      className="truncate flex-1"
                      style={{ color: 'var(--color-text-primary)' }}
                    >
                      {file.name}
                    </span>
                    <button
                      type="button"
                      onClick={() => removeFile(index)}
                      className="rc-iconbtn rc-iconbtn-sm rc-control ml-2"
                      aria-label={`Remove ${file.name}`}
                      title="Remove file"
                    >
                      <Icon name="close" size={14} />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
