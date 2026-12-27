import { KIND_LABELS } from '../../utils/referenceStatus'

// The kind of an unverified reference, as a small label under the metadata.
// The full explanation stands in the card (the core writes that sentence), so
// the tooltip only repeats detail.
const KIND_HINTS = {
  not_a_public_work: 'Personal communications, unpublished data, data on file and approval letters have no public record.',
  not_indexed_expected: 'This is a hint about where to look. It is not evidence that the work exists.',
}

export default function ReferenceKindBadge({ kind }) {
  if (!KIND_LABELS[kind]) return null
  return (
    <div className="mt-1">
      <span
        className="inline-flex items-center px-2 py-0.5 text-xs font-medium rounded-full whitespace-nowrap"
        style={{ color: 'var(--color-text-secondary)', border: '1px solid var(--color-border)' }}
        title={KIND_HINTS[kind]}
      >
        {KIND_LABELS[kind]}
      </span>
    </div>
  )
}
