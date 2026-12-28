import { describe, expect, it } from 'vitest'
import { formatCost, formatCostLabel, formatTokens, usageState } from './usageFormat'

describe('usage formatting', () => {
  it('writes token counts at a readable precision', () => {
    expect([0, undefined, 999, 1234, 45_600, 2_500_000].map(formatTokens))
      .toEqual(['0', '0', '999', '1.2K', '46K', '2.5M'])
  })

  it('never shows an unknown cost as free, nor an estimate as exact', () => {
    expect(formatCost(null)).toBe('Cost unknown')
    expect(formatCostLabel(null)).toBe('Cost unknown')
    expect(formatCost(0)).toBe('$0')
    expect(formatCost(0.004)).toBe('<$0.01')
    expect(formatCostLabel(0.0151)).toBe('est. $0.015')
    expect(formatCost(12.345)).toBe('$12.35')
  })

  it('tells "no usage recorded" from "no answer" and from "no price"', () => {
    expect(usageState(null)).toBe('loading')
    expect(usageState(null, true)).toBe('unavailable')
    expect(usageState({ recorded: false, input_tokens: 0 })).toBe('unavailable')
    expect(usageState({ input_tokens: 0, output_tokens: 0, calls: 0, cost_usd: 0 })).toBe('none')
    expect(usageState({ input_tokens: 10, output_tokens: 5, calls: 1, cost_usd: 0.1 })).toBe('priced')
    expect(usageState({ input_tokens: 10, output_tokens: 5, calls: 1, cost_usd: null })).toBe('unpriced')
  })
})
