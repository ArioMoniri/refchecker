/**
 * How LLM token counts and cost are written, shared by the per-check badge and
 * the batch view.
 *
 * Costs are estimates from a price table, so they are always labelled "est."
 * and never shown with more precision than an estimate has. `null` means that
 * no US dollar rate is known for a call; it must not read as free.
 */
export function formatTokens(n) {
  if (!n || n < 1000) return `${n || 0}`
  if (n < 10_000) return `${(n / 1000).toFixed(1)}K`
  if (n < 1_000_000) return `${Math.round(n / 1000)}K`
  return `${(n / 1_000_000).toFixed(1)}M`
}

export function formatCost(cost) {
  if (cost === null || cost === undefined) return 'Cost unknown'
  if (cost <= 0) return '$0'
  if (cost < 0.01) return '<$0.01'
  if (cost < 1) return `$${cost.toFixed(3)}`
  return `$${cost.toFixed(2)}`
}

/** The cost with its "est." label where it is an estimate. */
export function formatCostLabel(cost) {
  return cost > 0 ? `est. ${formatCost(cost)}` : formatCost(cost)
}

/**
 * What the badge can say about a usage snapshot.
 * @returns {'loading'|'unavailable'|'none'|'priced'|'unpriced'}
 */
export function usageState(usage, failed = false) {
  if (!usage) return failed ? 'unavailable' : 'loading'
  if (usage.recorded === false) return 'unavailable'
  const tokens = (usage.input_tokens || 0) + (usage.output_tokens || 0)
  if (tokens === 0 && !usage.calls) return 'none'
  return usage.cost_usd === null || usage.cost_usd === undefined ? 'unpriced' : 'priced'
}
