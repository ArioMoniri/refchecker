import { useConfigStore } from '../stores/useConfigStore'
import { useKeyStore } from '../stores/useKeyStore'

/** The user's own key for an LLM config (per-config key first, then the provider key). */
export function getConfigApiKey(keyStore, config) {
  if (!config) return null
  return keyStore.getKey(`llm:${config.id}`) ||
    (config.provider === 'litellm' ? null : keyStore.getKey(config.provider))
}

/**
 * The LLM / key fields a check request carries, read from the same stores the
 * single and batch checks use. Keys are the user's own (browser key store);
 * the server resolves anything missing exactly as it does for normal checks.
 */
export function collectLlmRequestFields() {
  const configStore = useConfigStore.getState()
  const config = configStore.getSelectedExtractionConfig?.() || configStore.getSelectedConfig?.() || null
  // None when no saved model can do this review: such a provider would be refused.
  const hallucinationConfig = configStore.getSelectedHallucinationConfig?.() || null
  const keyStore = useKeyStore.getState()
  const fields = {
    use_llm: !!config,
    llm_config_id: config?.id ?? null,
    llm_provider: config?.provider || null,
    llm_model: config?.model || null,
    api_key: getConfigApiKey(keyStore, config),
    hallucination_config_id: hallucinationConfig?.id ?? null,
    hallucination_provider: hallucinationConfig?.provider || null,
    hallucination_model: hallucinationConfig?.model || null,
    hallucination_api_key: getConfigApiKey(keyStore, hallucinationConfig),
    semantic_scholar_api_key: keyStore.getKey('semantic_scholar') || null,
  }
  return { fields, config, hallucinationConfig }
}

/** Append the non-empty fields to a FormData (booleans as 'true'/'false'). */
export function appendFields(formData, fields) {
  Object.entries(fields).forEach(([name, value]) => {
    if (value === null || value === undefined || value === '') return
    formData.append(name, typeof value === 'boolean' ? String(value) : String(value))
  })
  return formData
}

/** Drop empty values from a JSON payload. */
export function compactFields(fields) {
  return Object.fromEntries(
    Object.entries(fields).filter(([, value]) => value !== null && value !== undefined && value !== ''),
  )
}
