"""What was published about a cited work after it appeared.

Retractions, withdrawals, expressions of concern and corrections, plus the
journal version of a cited preprint. The command line, bulk runs and the web
UI all call :func:`check_notices`.
"""

from .check import (  # noqa: F401
    STATUS_CLEAN, STATUS_CONCERN, STATUS_CORRECTED, STATUS_NO_ID, STATUS_RETRACTED, STATUS_TITLE_DIFFERS,
    STATUS_UNKNOWN, STATUS_WITHDRAWN, attach_notices, check_notices, normalize_doi, summary_lines,
)
