/** Remove API keys, tokens and user names from text that is logged or copied out. */
export function redactText(s) {
  if (typeof s !== 'string') return s
  return s
    // "api_key": "..." in any JSON, also inside a quoted JSON string (request bodies).
    .replace(
      /((\\*)"[\w-]*(?:api[_-]?key|authorization|password|secret|token)[\w-]*\2"\s*:\s*\2")(?:(?!\2").)+/gi,
      '$1***REDACTED***',
    )
    .replace(/sk-[A-Za-z0-9_-]{8,}/g, 'sk-***REDACTED***')
    .replace(/AIza[A-Za-z0-9_-]{20,}/g, '***REDACTED***')
    .replace(/Bearer\s+[A-Za-z0-9._-]{8,}/gi, 'Bearer ***REDACTED***')
    .replace(/\/Users\/[^/\s"]+/g, '/Users/***')
    .replace(/\/home\/[^/\s"]+/g, '/home/***')
    .replace(/C:\\Users\\[^\\]+/g, 'C:\\Users\\***')
}
