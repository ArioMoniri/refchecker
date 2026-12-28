import { useState } from 'react'
import { Spinner } from './Icon'

/**
 * Reusable button component with variants — the SINGLE SOURCE OF TRUTH for the
 * article-level action controls (BUTTON_DESIGN §1.2). The five action panels
 * (RetractionCheck, GapFinder, CitationIntegrity, ArticleAssistant, the
 * AI-likelihood row) all render through this component plus its IconButton /
 * SplitButton siblings, so they read as ONE family.
 *
 * Click-state stability (R52 / BUTTON_DESIGN §1.3): no state changes a control's
 * width, height, border-radius, or border. Hover swaps ONLY the background to an
 * exact hoverBg token; disabled keeps the variant fill/border and only dims via
 * opacity:0.6; loading swaps ONLY the fixed icon slot to a spinner — the label
 * width is reserved by the caller's sizer-grid (§3.1).
 */
export default function Button({
  children,
  variant = 'primary',
  size = 'md',
  disabled = false,
  loading = false,
  icon = null,
  className = '',
  style: styleProp = {},
  ...props
}) {
  // Hover is state-driven, not an imperative DOM mutation: if the button
  // becomes disabled/loading (or its variant changes) while the cursor is over
  // it, mouseLeave never restores the base fill and the hover colour sticks.
  const [isHovered, setIsHovered] = useState(false)
  // For non-pill sizes keep the existing Tailwind look. For pill, geometry comes
  // entirely from inline --control-* tokens so height/radius are fixed.
  const baseStyles = 'inline-flex items-center justify-center font-medium transition-colors rc-control'
  const legacyShape = size === 'pill' ? '' : 'rounded-lg'

  const variants = {
    primary: {
      backgroundColor: 'var(--color-accent)',
      color: 'var(--color-on-accent)',
      border: 'none',
      hoverBg: 'var(--color-accent-hover)',
    },
    secondary: {
      backgroundColor: 'var(--color-bg-tertiary)',
      color: 'var(--color-text-primary)',
      border: 'none',
      hoverBg: 'var(--color-bg-hover)',
    },
    danger: {
      backgroundColor: 'var(--color-destructive)',
      color: '#ffffff',
      border: 'none',
      hoverBg: 'var(--color-destructive-hover)',
    },
    ghost: {
      backgroundColor: 'transparent',
      color: 'var(--color-text-secondary)',
      border: 'none',
      hoverBg: 'var(--color-bg-tertiary)',
    },
    // --- New action-family variants (BUTTON_DESIGN §1.2). Every fill/hover is an
    // exact token; border-color does NOT change on hover, so geometry is fixed. ---
    outline: {
      backgroundColor: 'var(--outline-fill)',
      color: 'var(--color-text-primary)',
      border: 'var(--control-border)',
      hoverBg: 'var(--outline-fill-hover)',
    },
    'status-success': {
      backgroundColor: 'var(--status-success-fill)',
      color: 'var(--color-success)',
      border: '1px solid var(--color-success)',
      hoverBg: 'var(--status-success-fill-hover)',
    },
    'status-warning': {
      backgroundColor: 'var(--status-warning-fill)',
      color: 'var(--color-warning)',
      border: '1px solid var(--color-warning)',
      hoverBg: 'var(--status-warning-fill-hover)',
    },
    'status-error': {
      backgroundColor: 'var(--status-error-fill)',
      color: 'var(--color-error)',
      border: '1px solid var(--color-error)',
      hoverBg: 'var(--status-error-fill-hover)',
    },
  }

  const sizes = {
    sm: 'px-3 h-7 text-xs gap-1.5',
    form: 'px-3 h-8 text-[13px] gap-1.5',
    md: 'px-4 h-9 text-sm gap-2',
    lg: 'px-5 h-11 text-sm gap-2',
    // pill height/padding/radius come from inline style below, not Tailwind.
    pill: '',
  }

  const style = variants[variant] || variants.primary
  const isPill = size === 'pill'

  // Pill geometry — fixed height/radius/padding so content swaps never reflow.
  const pillStyle = isPill ? {
    height: 'var(--control-h)',
    minHeight: 'var(--control-h)',
    padding: '0 var(--control-pad-x)',
    borderRadius: 'var(--control-radius)',
    fontSize: 'var(--control-font)',
    fontWeight: 'var(--control-font-weight)',
    lineHeight: 1,
    boxSizing: 'border-box',
    gap: 'var(--control-gap)',
    transition: 'var(--control-transition)',
  } : {}

  return (
    <button
      className={`${baseStyles} ${legacyShape} ${sizes[size] ?? ''} ${className}`.trim()}
      style={{
        backgroundColor: (!disabled && !loading && isHovered)
          ? style.hoverBg
          : style.backgroundColor,
        // Disabled keeps the variant fill/text and only dims (BUTTON_DESIGN §1.3)
        // — swapping to grey makes a disabled pill read as a different chip (R52).
        color: style.color,
        border: style.border,
        cursor: disabled ? 'default' : 'pointer',
        opacity: (disabled || loading) ? 0.6 : 1,
        ...pillStyle,
        ...styleProp,
      }}
      disabled={disabled || loading}
      onMouseEnter={() => setIsHovered(true)}
      onMouseLeave={() => setIsHovered(false)}
      {...props}
    >
      {/* Fixed 16×16 icon slot (BUTTON_DESIGN §1.4 / §3.1): holds the icon at
          rest and the spinner while loading. Because the box is fixed, the
          icon↔spinner swap never moves the label. Only rendered for pill size
          when there is an icon or a loading state; legacy sizes keep the old
          inline-spinner-then-children layout. */}
      {isPill && (icon || loading) ? (
        <span
          aria-hidden={loading ? 'true' : undefined}
          style={{
            display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
            width: 'var(--control-icon-slot)', height: 'var(--control-icon-slot)', flex: 'none',
          }}
        >
          {loading ? <Spinner size={14} /> : icon}
        </span>
      ) : null}
      {!isPill && (loading ? <Spinner /> : icon)}
      {children}
    </button>
  )
}

