"""Version constants of the citation check.

Every constant takes part in a cache key or is written to the export, so a
changed rule can never be mistaken for an old result. Bump the constant in the
same change that alters the behaviour it names.
"""

EXPORT_SCHEMA_VERSION = 1
SEGMENT_VERSION = 'segment-2'
SPLIT_PROMPT_VERSION = 'split-1'
JUDGE_PROMPT_VERSION = 'judge-1'
RETRIEVAL_VERSION = 'bm25-1'
NORMALISER_VERSION = 'quote-2'
RULES_VERSION = 'rules-5'


def versions() -> dict:
    """All versions, plus the app version, as recorded in a run."""
    from refchecker.__version__ import __version__

    return {
        'app': __version__,
        'schema': EXPORT_SCHEMA_VERSION,
        'segment': SEGMENT_VERSION,
        'split_prompt': SPLIT_PROMPT_VERSION,
        'judge_prompt': JUDGE_PROMPT_VERSION,
        'retrieval': RETRIEVAL_VERSION,
        'normaliser': NORMALISER_VERSION,
        'rules': RULES_VERSION,
    }
