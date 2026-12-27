"""Compatibility import path for the inline-citation numbering audit.

The implementation is in ``refchecker.claims.numbering`` so the core, the CLIs
and the web backend share one copy of the marker logic.
"""

from refchecker.claims import numbering as _numbering
from refchecker.claims.numbering import (  # noqa: F401
    apply_renumber,
    inline_citation_report,
    renumber_preview,
)

__all__ = ["inline_citation_report", "renumber_preview", "apply_renumber"]


def __getattr__(name):
    """Expose the module's private helpers under the old import path."""
    return getattr(_numbering, name)
