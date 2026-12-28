import GlassSurface from './GlassSurface'

/**
 * A floating bar of chrome: the top bar, a sticky toolbar, a viewer toolbar.
 * Content scrolls beneath it. Put controls in it, never results or prose.
 *
 * @param {'top'|'sticky'|'floating'} position
 *   top: laid over the scroller; sticky: sticks inside it; floating: placed by the caller.
 */
export default function GlassBar({
  as: Tag = 'div',
  position = 'sticky',
  className = '',
  children,
  ...props
}) {
  return (
    <Tag className={`rc-glass-bar rc-glass-bar-${position} ${className}`.trim()} {...props}>
      <GlassSurface kind="bar" />
      <div className="rc-glass-bar-content">{children}</div>
    </Tag>
  )
}
