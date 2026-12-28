import Icon from '../common/Icon'
import { useCuratorStore } from '../../stores/useCuratorStore'

/** Sidebar entry; the workspace returns focus here when it closes. */
export default function CuratorButton({ onOpen }) {
  const open = useCuratorStore((s) => s.open)
  return (
    <button
      type="button"
      id="curator-open"
      onClick={() => { open(); onOpen?.() }}
      className="rc-nav-item"
      title="Find open-access full text and extract tables from papers"
    >
      <Icon name="table" size={18} />
      <span>Full text &amp; datasets</span>
    </button>
  )
}
