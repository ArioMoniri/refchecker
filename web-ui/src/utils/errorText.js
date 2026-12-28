/** The same for a request that asked for a file: its error body arrives as a Blob. */
export async function fileErrorText(error) {
  const body = error?.response?.data
  if (typeof Blob === 'undefined' || !(body instanceof Blob)) return errorText(error)
  let data = null
  try { data = JSON.parse(await body.text()) } catch { /* not JSON: the status has to do */ }
  return errorText({ ...error, response: { ...error.response, data } })
}

/**
 * Why a request failed, in a sentence for the reader. The server's own reason
 * comes first; without an answer the server could not be reached.
 */
export function errorText(error) {
  const detail = error?.response?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return /[.!?]$/.test(detail.trim()) ? detail.trim() : `${detail.trim()}.`
  if (error?.response) return `The server answered with an error (${error.response.status}). Try again.`
  if (error?.isAxiosError || error?.code) return 'The server did not answer. Check that RefChecker is running, then try again.'
  return error?.message ? `${error.message}${/[.!?]$/.test(error.message) ? '' : '.'}` : 'Try again.'
}
