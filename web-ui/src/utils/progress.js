/** The percentage the backend writes in its download message, as "(43%)". */
export function shareFromMessage(message) {
  const match = /\((\d{1,3})%\)/.exec(message || '')
  return match ? Math.min(100, Number(match[1])) / 100 : null
}
