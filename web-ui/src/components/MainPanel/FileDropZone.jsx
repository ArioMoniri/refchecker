import { useRef } from 'react'
import Icon from '../common/Icon'
import { formatFileSize } from '../../utils/formatters'

/**
 * File drop zone component for drag-and-drop file uploads
 */
export default function FileDropZone({
  file,
  isDragging,
  error,
  onDragEnter,
  onDragLeave,
  onDragOver,
  onDrop,
  onFileSelect,
  onClear,
  disabled,
}) {
  const inputRef = useRef(null)

  const handleClick = () => {
    if (!disabled && inputRef.current) {
      inputRef.current.click()
    }
  }

  return (
    <div>
      <div
        onClick={handleClick}
        onDragEnter={onDragEnter}
        onDragLeave={onDragLeave}
        onDragOver={onDragOver}
        onDrop={onDrop}
        className={`drop-zone relative rounded-lg p-8 text-center cursor-pointer ${isDragging ? 'active' : ''}`}
        style={{
          borderColor: isDragging 
            ? 'var(--color-accent)' 
            : error 
              ? 'var(--color-error)' 
              : 'var(--color-border-control)',
          backgroundColor: isDragging 
            ? 'var(--color-info-bg)' 
            : 'transparent',
          opacity: disabled ? 0.6 : 1,
          cursor: disabled ? 'not-allowed' : 'pointer',
        }}
      >
        <input
          ref={inputRef}
          type="file"
          onChange={(e) => { onFileSelect(e); e.target.value = '' }}
          accept=".pdf,.txt,.tex,.latex,.bib,.bbl,.docx,.odt,.rtf,.md,.markdown,.html,.htm"
          className="hidden"
          disabled={disabled}
        />

        {file ? (
          <div className="space-y-2">
            <div className="flex items-center justify-center gap-2">
              <Icon name="file" size={18} style={{ color: 'var(--color-text-secondary)' }} />
              <span 
                className="font-medium"
                style={{ color: 'var(--color-text-primary)' }}
              >
                {file.name}
              </span>
            </div>
            <p 
              className="text-sm"
              style={{ color: 'var(--color-text-muted)' }}
            >
              {formatFileSize(file.size)}
            </p>
            {!disabled && (
              <button
                onClick={(e) => {
                  e.stopPropagation()
                  onClear()
                }}
                type="button"
                className="rc-text-btn"
              >
                Choose different file
              </button>
            )}
          </div>
        ) : (
          <div className="space-y-2">
            <Icon name="upload" size={18} className="mx-auto" style={{ color: 'var(--color-text-secondary)' }} />
            <p style={{ color: 'var(--color-text-primary)' }}>
              {/* The zone around it takes the click; the button serves the keyboard. */}
              <button type="button" className="rc-text-btn" style={{ fontSize: 'inherit' }} disabled={disabled}>
                Click to upload
              </button>
              {' '}or drag and drop
            </p>
            <p 
              className="text-sm"
              style={{ color: 'var(--color-text-muted)' }}
            >
              PDF, DOCX, ODT, RTF, TXT, TeX, BibTeX (.bib, .bbl), Markdown or HTML, up to 25 MB
            </p>
          </div>
        )}
      </div>

      {/* Error message */}
      {error && (
        <p 
          role="alert"
          className="mt-2 text-sm"
          style={{ color: 'var(--color-error)' }}
        >
          {error}
        </p>
      )}
    </div>
  )
}
