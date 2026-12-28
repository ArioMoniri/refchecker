import { useId } from 'react'
import { Switch as GlassSwitch } from 'glisse'

/**
 * An on/off setting that applies at once. In a form that is submitted later,
 * use a checkbox instead.
 */
export default function Switch({ checked, onCheckedChange, label, hint, disabled = false, ...props }) {
  const id = useId()
  return (
    <div className="rc-switch-row">
      <div className="min-w-0">
        <label htmlFor={id} className="rc-switch-label">{label}</label>
        {hint && <p id={`${id}-hint`} className="rc-hint">{hint}</p>}
      </div>
      <GlassSwitch
        id={id}
        checked={!!checked}
        onCheckedChange={onCheckedChange}
        disabled={disabled}
        aria-describedby={hint ? `${id}-hint` : undefined}
        data-glisse-refraction="on"
        {...props}
      />
    </div>
  )
}
