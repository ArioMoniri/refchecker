import EmptyState from '../common/EmptyState'

// Why there is nothing to list. Only a completed run has shown that the
// document holds no references.
export default function NoReferences({ runStatus, onOpenSettings, aiOnly = false }) {
  if (runStatus === 'completed' && aiOnly) {
    return (
      <EmptyState icon="info" title="References were not checked">
        This run used “AI detection only”, so the reference list was not read. The result of the text check, or the reason there is none, is in the AI-text panel above. To check the references too, choose “Reference check + AI detection” in Settings, AI Detection, and run the check again.
      </EmptyState>
    )
  }
  if (runStatus === 'cancelled') {
    return (
      <EmptyState icon="alert" title="This check was stopped">
        No result was saved before it stopped, so this says nothing about the references in the document. Run the check again to see them.
      </EmptyState>
    )
  }
  if (runStatus === 'error') {
    return (
      <EmptyState icon="alert" title="This check failed">
        It ended before any reference was saved, so this says nothing about the references in the document. The reason is shown above when the server gave one.
      </EmptyState>
    )
  }
  if (runStatus === 'completed') {
    return (
      <EmptyState
        icon="alert"
        title="No references found in this document"
        action={(
          <button type="button" className="rc-btn rc-btn-form rc-btn-outline rc-control" onClick={onOpenSettings}>
            Open extraction settings
          </button>
        )}
      >
        The extractor finished but produced zero references. The file may have no bibliography, the wrong format, or the extraction mode may need to be changed (Settings, Reference Extraction).
      </EmptyState>
    )
  }
  return (
    <EmptyState icon="file" title="No references extracted yet">
      References will appear here as they are found.
    </EmptyState>
  )
}
