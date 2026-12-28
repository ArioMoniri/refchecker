import { useRef, useState } from 'react'
import { useSettingsStore } from '../../stores/useSettingsStore'
import { useAuthStore } from '../../stores/useAuthStore'
import { Checkbox, ErrorText } from '../Research/ui'

/**
 * Optional verification sources, one checkbox each. The list comes from the
 * core registry (checkers/extra_sources.py), so a source that is not offered
 * never appears.
 */
export default function ExtraSources() {
  const { settings, updateSetting, error: loadError } = useSettingsStore()
  const multiuser = useAuthStore(state => state.multiuser)
  const user = useAuthStore(state => state.user)
  // The choice on screen while a save runs, or null. The boxes stay enabled: a
  // disabled box would flicker and drop the keyboard focus on every change.
  const [pending, setPending] = useState(null)
  const wanted = useRef(null)
  const [failed, setFailed] = useState(false)
  const setting = settings?.extra_sources
  if (!setting) {
    return loadError
      ? <ErrorText>Could not load the source list. Close Settings and open it again.</ErrorText>
      : null
  }
  if (!Array.isArray(setting.options) || setting.options.length === 0) return null

  const split = value => String(value || '').split(',').filter(Boolean)
  const chosen = split(pending ?? setting.value)
  const toggle = async (name, on) => {
    const saving = wanted.current !== null
    const current = split(wanted.current ?? setting.value)
    const value = setting.options.map(option => option.name)
      .filter(option => (option === name ? on : current.includes(option))).join(',')
    wanted.current = value
    setPending(value)
    if (saving) return // the running save below picks up the newer choice
    setFailed(false)
    let sent
    let saved
    do {
      sent = wanted.current
      await updateSetting('extra_sources', sent)
      // The store goes back to the saved value when the server refuses.
      saved = (useSettingsStore.getState().settings.extra_sources?.value || '') === sent
    } while (saved && wanted.current !== sent)
    wanted.current = null
    setPending(null)
    setFailed(!saved)
  }

  return (
    <fieldset className="py-3 border-b" style={{ borderColor: 'var(--color-border)' }}>
      <legend className="sr-only">{setting.label}</legend>
      <div className="font-medium" aria-hidden="true" style={{ color: 'var(--color-text-primary)' }}>{setting.label}</div>
      <p className="text-sm mt-0.5 mb-2" style={{ color: 'var(--color-text-secondary)' }}>{setting.description}</p>
      <div className="space-y-2">
        {setting.options.map(option => (
          <Checkbox
            key={option.name}
            id={`extra-source-${option.name}`}
            label={option.label}
            hint={option.hint}
            checked={chosen.includes(option.name)}
            disabled={multiuser && !user?.is_admin}
            onChange={on => toggle(option.name, on)}
          />
        ))}
      </div>
      {failed && <ErrorText>Could not save. Try again.</ErrorText>}
    </fieldset>
  )
}
