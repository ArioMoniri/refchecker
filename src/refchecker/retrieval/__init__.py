"""Open-access full-text retrieval shared by the CLI, bulk runs and the web UI.

:func:`refchecker.retrieval.cascade.find_full_text` tries an ordered list of
open-access sources for one paper and returns the text with page and section
structure, the licence, the source URL and one trace entry per source.
"""

from refchecker.retrieval.cascade import FinderOptions, UploadedFile, find_full_text  # noqa: F401
from refchecker.retrieval.models import (  # noqa: F401
    Block, Document, FullTextResult, PaperIds, SourceFile, StepTrace,
)
