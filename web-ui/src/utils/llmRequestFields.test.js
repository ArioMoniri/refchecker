import { expect, it } from 'vitest'
import { useConfigStore } from '../stores/useConfigStore'
import { collectLlmRequestFields } from './llmRequestFields'

it('sends no hallucination model when none of the saved ones can do that review', () => {
  // The server refuses such a provider, and with it the whole check.
  useConfigStore.setState({ configs: [{ id: 3, provider: 'vllm', model: 'local', has_key: true }], selectedExtractionConfigId: 3, selectedConfigId: 3, selectedHallucinationConfigId: null })
  const { fields } = collectLlmRequestFields()
  expect(fields).toMatchObject({ use_llm: true, llm_config_id: 3, hallucination_config_id: null, hallucination_provider: null })
})
