"""
Configuration settings for RefChecker
"""

import copy
import logging
import os
from typing import Dict, Any, Callable, Optional

logger = logging.getLogger(__name__)


# ── API key resolution ────────────────────────────────────────────────
# Canonical env-var fallback chains.  Every component that needs an API
# key should call ``resolve_api_key`` instead of duplicating the logic.

_PROVIDER_ENV_VARS: Dict[str, list] = {
    'openai':    ['OPENAI_API_KEY', 'REFCHECKER_OPENAI_API_KEY', 'OPENAI_CHAT_KEY'],
    'anthropic': ['ANTHROPIC_API_KEY', 'REFCHECKER_ANTHROPIC_API_KEY'],
    'google':    ['GOOGLE_API_KEY', 'REFCHECKER_GOOGLE_API_KEY'],
    'azure':     ['AZURE_OPENAI_API_KEY', 'REFCHECKER_AZURE_API_KEY'],
}

_ENDPOINT_ENV_VARS: Dict[str, list] = {
    'openai': ['OPENAI_CHAT_ENDPOINT'],
    'azure':  ['AZURE_OPENAI_ENDPOINT', 'REFCHECKER_AZURE_ENDPOINT'],
}


def resolve_api_key(provider: str, override: Optional[str] = None) -> Optional[str]:
    """Return the first available API key for *provider*.

    Checks *override* first, then walks the canonical env-var list.
    """
    if override:
        return override
    for var in _PROVIDER_ENV_VARS.get(provider, []):
        val = os.getenv(var)
        if val:
            return val
    return None


def resolve_endpoint(provider: str, override: Optional[str] = None) -> Optional[str]:
    """Return the first available endpoint for *provider*."""
    if override:
        return override
    for var in _ENDPOINT_ENV_VARS.get(provider, []):
        val = os.getenv(var)
        if val:
            return val
    return None


def endpoint_for_key(provider: str, api_key: Optional[str], endpoint: Optional[str] = None) -> Optional[str]:
    """*endpoint*, or the one from the environment if it belongs to *api_key*.

    ``OPENAI_CHAT_ENDPOINT`` belongs to the OpenAI key in the environment. A
    different key that a user entered must not be sent there.
    """
    if endpoint:
        return endpoint
    if provider == 'openai' and api_key and api_key != resolve_api_key(provider):
        return None
    return resolve_endpoint(provider)


def shared_server() -> bool:
    """Whether the web app serves several accounts (``REFCHECKER_MULTIUSER``)."""
    return os.getenv('REFCHECKER_MULTIUSER', '').strip().lower() in ('1', 'true', 'yes')


def llm_only_extraction() -> bool:
    """Whether BibTeX and LaTeX reference lists go to the LLM instead of the parser.

    ``REFCHECKER_EXTRACTION_MODE=llm-only``; the web app sets it from its settings.
    """
    return os.getenv('REFCHECKER_EXTRACTION_MODE', '').strip().lower() == 'llm-only'


_PROVIDER_PACKAGES = {
    'openai': 'openai', 'chatgpt': 'openai', 'azure': 'openai', 'vllm': 'openai',
    'anthropic': 'anthropic', 'google': 'google-genai', 'litellm': 'litellm',
}


def provider_requirements(provider: str) -> str:
    """What *provider* needs before it can be used, for error messages."""
    package = _PROVIDER_PACKAGES.get(provider)
    if not package:
        return 'It is not a supported provider.'
    install = f"the Python package '{package}'"
    if provider == 'vllm':
        return f'It needs a running server at the endpoint that serves the model, and {install}.'
    if provider == 'azure':
        return f'It needs an API key, the endpoint of your resource and {install}.'
    if provider == 'litellm':
        return f"It needs {install} (pip install 'academic-refchecker[litellm]')."
    if provider == 'chatgpt':
        return f'It needs a connected ChatGPT account and {install}.'
    return f'It needs an API key and {install}.'


# ── Default models per provider ───────────────────────────────────────
# Single source of truth for all model names used across the codebase.
#
# These are only *defaults* and offline fallbacks: any model id the provider
# serves can be typed in (CLI ``--llm-model``, WebUI Settings), and the live
# list comes from ``refchecker.llm.model_catalog.list_available_models``.
# Ids were checked against the providers' model pages in December 2026
# (``gpt-4.1`` snapshots shut down 2027-01-14, replacement ``gpt-6-luna``;
# ``gemini-3.1-flash-lite-preview`` is shut down, its stable id is
# ``gemini-3.1-flash-lite``). When one is retired, update it here only.

DEFAULT_EXTRACTION_MODELS: Dict[str, str] = {
    'openai':    'gpt-6-luna',
    'chatgpt':   'gpt-6.1-sol',
    'anthropic': 'claude-sonnet-4-6',
    'google':    'gemini-3.1-flash-lite',
    # Azure takes the *deployment* name, which the user chooses. gpt-4.1 can no
    # longer be deployed by new Azure customers and retires on 2027-04-14.
    'azure':     'gpt-6-luna',
    'vllm':      'meta-llama/Llama-3.1-8B-Instruct',
    # LiteLLM model ids are ``<provider>/<model>`` (bedrock/..., vertex_ai/...).
    'litellm':   'anthropic/claude-sonnet-4-6',
}

DEFAULT_HALLUCINATION_MODELS: Dict[str, str] = {
    'openai':    'gpt-6-luna',
    'chatgpt':   'gpt-6.1-sol',
    'anthropic': 'claude-sonnet-4-6',
    'google':    'gemini-3.1-flash-lite',
    'azure':     'gpt-6-luna',
    'vllm':      'meta-llama/Llama-3.1-8B-Instruct',
    'litellm':   'anthropic/claude-sonnet-4-6',
}

DEFAULT_WEB_SEARCH_MODELS: Dict[str, str] = {
    'openai':    'gpt-6-luna',
    'anthropic': 'claude-sonnet-4-6',
    'google':    'gemini-3.1-flash-lite',
}

# Small curated list shown ONLY when a provider's live model list cannot be
# fetched (no key, offline, provider error). Newest first. Results built from
# it are flagged as a fallback; it is never used to validate a model id.
CURATED_FALLBACK_MODELS: Dict[str, list] = {
    'openai': [
        'gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-luna',
    ],
    'chatgpt': ['gpt-6.1-sol'],
    'anthropic': [
        'claude-fable-5-2', 'claude-opus-5-6', 'claude-sonnet-5-6',
        'claude-haiku-5-5', 'claude-sonnet-4-6', 'claude-haiku-4-5',
    ],
    'google': [
        'gemini-4-carbon', 'gemini-4-neon', 'gemini-4-hydrogen',
        'gemini-3.8-flash', 'gemini-3.6-flash',
        'gemini-3.5-flash-lite', 'gemini-3.1-flash-lite',
    ],
    # Azure model ids are deployment names; these are the usual base names.
    'azure': [
        'gpt-6-astra', 'gpt-6.1-sol', 'gpt-6.1-terra', 'gpt-6-luna',
    ],
    'vllm': [
        'meta-llama/Llama-3.3-70B-Instruct', 'meta-llama/Llama-3.1-8B-Instruct',
        'mistralai/Mistral-7B-Instruct-v0.3', 'Qwen/Qwen2.5-7B-Instruct',
    ],
    # LiteLLM ids are "<provider>/<model>"; any id LiteLLM supports can be typed in.
    'litellm': [
        'anthropic/claude-sonnet-5-6', 'anthropic/claude-sonnet-4-6',
        'openai/gpt-6-luna', 'gemini/gemini-3.1-flash-lite',
        'ollama/llama3.1',
    ],
}

LLM_PROVIDERS = ('openai', 'chatgpt', 'anthropic', 'google', 'azure', 'vllm', 'litellm')

# Providers that can perform hallucination checking (i.e. have web-search
# capability so the LLM can verify references against the live web).
# vLLM is excluded because local models cannot perform web searches.
# LiteLLM uses web search for models that support it and plain chat otherwise.
HALLUCINATION_CAPABLE_PROVIDERS = frozenset({'openai', 'chatgpt', 'anthropic', 'google', 'azure', 'litellm'})


# Default configuration
DEFAULT_CONFIG = {
    # API Settings
    "semantic_scholar": {
        "base_url": "https://api.semanticscholar.org/graph/v1",
        "rate_limit_delay": 1.0,
        "max_retries": 3,
        "timeout": 30,
    },
    
    "arxiv": {
        "base_url": "https://export.arxiv.org/api/query",
        "rate_limit_delay": 3.0,
        "max_retries": 5,
        "timeout": 30,
    },
    
    "arxiv_citation": {
        "base_url": "https://arxiv.org/bibtex",
        "rate_limit_delay": 3.0,  # Share rate limiting with other ArXiv endpoints
        "timeout": 30,
        "use_as_authoritative": True,  # Use ArXiv BibTeX as authoritative source
        "enabled": True,  # Enable ArXiv citation checker in hybrid checker
    },
    
    # Processing Settings
    "processing": {
        "max_papers": 50,
        "days_back": 365,
        "batch_size": 100,
    },
    
    # Output Settings
    "output": {
        "debug_dir": "debug",
        "logs_dir": "logs", 
        "output_dir": "output",
        "validation_output_dir": "validation_output",
    },
    
    # Database Settings
    "database": {
        "default_path": "semantic_scholar_db/semantic_scholar.db",
        "download_batch_size": 100,
    },
    
    # Text Processing Settings
    "text_processing": {
        "similarity_threshold": 0.8,
        "max_title_similarity": 0.8,
        "max_author_similarity": 0.7,
        "year_tolerance": 1,
    },
    
    # LLM Settings
    "llm": {
        "enabled": False,
        "provider": "openai",
        "fallback_enabled": True,
        "parallel_chunks": True,  # Enable parallel chunk processing
        "max_chunk_workers": 4,   # Maximum number of parallel workers for chunk processing
        "openai": {
            "model": DEFAULT_EXTRACTION_MODELS['openai'],
            "max_tokens": 4000,
            "temperature": 0.1,
            "timeout": 30,
        },
        "chatgpt": {
            "model": DEFAULT_EXTRACTION_MODELS['chatgpt'],
            "max_tokens": 4000,
            "timeout": 90,
        },
        "anthropic": {
            "model": DEFAULT_EXTRACTION_MODELS['anthropic'],
            "max_tokens": 4000,
            "temperature": 0.1,
            "timeout": 30,
        },
        "google": {
            "model": DEFAULT_EXTRACTION_MODELS['google'],
            "max_tokens": 4000,
            "temperature": 0.1,
            "timeout": 30,
        },
        "azure": {
            "model": DEFAULT_EXTRACTION_MODELS['azure'],
            "max_tokens": 4000,
            "temperature": 0.1,
            "timeout": 30,
        },
        "vllm": {
            "model": DEFAULT_EXTRACTION_MODELS['vllm'],
            "max_tokens": 4000,
            "temperature": 0.1,
            "timeout": 30,
            "server_url": "http://localhost:8000",
            "download_path": "./models",
            "auto_download": True,
        },
        "litellm": {
            "model": DEFAULT_EXTRACTION_MODELS['litellm'],
            "max_tokens": 4000,
            "temperature": 0.1,
            "timeout": 30,
        },
    }
}

def _env_number(name: str, cast: Callable[[str], Any], default: Any) -> Any:
    """A number from the environment; the default, with a warning, when it is not one."""
    try:
        return cast(os.environ[name].strip())
    except ValueError:
        logger.warning("%s is not a number; it is ignored", name)
        return default


def get_config() -> Dict[str, Any]:
    """Get configuration with environment variable overrides"""
    # A deep copy: a shallow one would write environment values, keys included,
    # into the defaults, where they would outlive the environment variable.
    config = copy.deepcopy(DEFAULT_CONFIG)
    
    # Override with environment variables if present
    if os.getenv("SEMANTIC_SCHOLAR_API_KEY"):
        config["semantic_scholar"]["api_key"] = os.getenv("SEMANTIC_SCHOLAR_API_KEY")
    
    if os.getenv("REFCHECKER_DEBUG"):
        config["debug"] = os.getenv("REFCHECKER_DEBUG").lower() == "true"
    
    if os.getenv("REFCHECKER_OUTPUT_DIR"):
        config["output"]["output_dir"] = os.getenv("REFCHECKER_OUTPUT_DIR")
    
    # LLM configuration from environment variables
    if os.getenv("REFCHECKER_USE_LLM"):
        config["llm"]["enabled"] = os.getenv("REFCHECKER_USE_LLM").lower() == "true"
    
    if os.getenv("REFCHECKER_LLM_PROVIDER"):
        config["llm"]["provider"] = os.getenv("REFCHECKER_LLM_PROVIDER")
    
    if os.getenv("REFCHECKER_LLM_FALLBACK_ON_ERROR"):
        config["llm"]["fallback_enabled"] = os.getenv("REFCHECKER_LLM_FALLBACK_ON_ERROR").lower() == "true"
    
    # Provider-specific API keys and endpoints via shared resolver
    for provider in ('openai', 'anthropic', 'google', 'azure'):
        key = resolve_api_key(provider)
        if key:
            config["llm"][provider]["api_key"] = key
        endpoint = resolve_endpoint(provider)
        if endpoint:
            config["llm"][provider]["endpoint"] = endpoint
    
    # vLLM configuration
    if os.getenv("REFCHECKER_VLLM_SERVER_URL"):
        config["llm"]["vllm"]["server_url"] = os.getenv("REFCHECKER_VLLM_SERVER_URL")
    
    if os.getenv("REFCHECKER_VLLM_DOWNLOAD_PATH"):
        config["llm"]["vllm"]["download_path"] = os.getenv("REFCHECKER_VLLM_DOWNLOAD_PATH")
    
    if os.getenv("REFCHECKER_VLLM_AUTO_DOWNLOAD"):
        config["llm"]["vllm"]["auto_download"] = os.getenv("REFCHECKER_VLLM_AUTO_DOWNLOAD").lower() == "true"
    
    # Parallel processing configuration
    if os.getenv("REFCHECKER_LLM_PARALLEL_CHUNKS"):
        config["llm"]["parallel_chunks"] = os.getenv("REFCHECKER_LLM_PARALLEL_CHUNKS").lower() == "true"
    
    if os.getenv("REFCHECKER_LLM_MAX_CHUNK_WORKERS"):
        config["llm"]["max_chunk_workers"] = max(1, _env_number(
            "REFCHECKER_LLM_MAX_CHUNK_WORKERS", int, config["llm"]["max_chunk_workers"]))
    
    # Model configuration
    if os.getenv("REFCHECKER_LLM_MODEL"):
        provider = config["llm"]["provider"]
        if provider in config["llm"]:
            config["llm"][provider]["model"] = os.getenv("REFCHECKER_LLM_MODEL")
    
    if os.getenv("REFCHECKER_LLM_MAX_TOKENS"):
        provider = config["llm"]["provider"]
        if provider in config["llm"]:
            value = _env_number("REFCHECKER_LLM_MAX_TOKENS", int, config["llm"][provider].get("max_tokens"))
            if value is not None:
                config["llm"][provider]["max_tokens"] = value
    
    if os.getenv("REFCHECKER_LLM_TEMPERATURE"):
        provider = config["llm"]["provider"]
        if provider in config["llm"]:
            value = _env_number("REFCHECKER_LLM_TEMPERATURE", float, config["llm"][provider].get("temperature"))
            if value is not None:
                config["llm"][provider]["temperature"] = value
    
    return config