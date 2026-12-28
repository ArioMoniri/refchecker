"""Old import path of the notice check.

The implementation is ``refchecker.notices`` in the shared core, so the
command line, bulk runs and the web app give the same results.
"""

from refchecker.notices import check_notices as check_retractions, normalize_doi, summary_lines  # noqa: F401
