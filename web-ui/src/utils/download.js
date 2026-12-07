/**
 * Save a Blob through a temporary object URL and anchor click.
 *
 * Shared by every download in the app (report exports, research and
 * benchmark files). It works the same in the browser and in the desktop app,
 * whose webview hands anchor downloads to the system save location.
 */
export function downloadBlob(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 4000)
}

/** Read the filename from a Content-Disposition header, if there is one. */
export function filenameFromDisposition(header, fallback) {
  if (!header) return fallback
  const star = /filename\*=(?:UTF-8'')?([^;]+)/i.exec(header)
  if (star) {
    try {
      return decodeURIComponent(star[1].trim().replace(/^"|"$/g, ''))
    } catch {
      /* fall through to the plain form */
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header)
  return plain ? plain[1].trim() : fallback
}
