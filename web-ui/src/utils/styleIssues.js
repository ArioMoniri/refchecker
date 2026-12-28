import { filterIssuesForStyle } from './formatters'

/**
 * The reference as the chosen citation style counts it. Differences the style
 * allows leave `errors` and `warnings` and go to `style_hidden`, so the view
 * can still show them: not counted is not the same as resolved.
 * Returns the same object when nothing is hidden.
 */
export function applyStyleToReference(ref, style) {
  if (!ref) return ref
  const errors = filterIssuesForStyle(ref.errors, ref, style)
  const warnings = filterIssuesForStyle(ref.warnings, ref, style)
  const hidden = [
    ...(ref.errors || []).filter((issue) => !errors.includes(issue)),
    ...(ref.warnings || []).filter((issue) => !warnings.includes(issue)),
  ]
  return hidden.length ? { ...ref, errors, warnings, style_hidden: hidden } : ref
}

export const countHiddenByStyle = (references) => (references || [])
  .reduce((n, ref) => n + (ref?.style_hidden?.length || 0), 0)
