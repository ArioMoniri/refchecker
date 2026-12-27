#!/usr/bin/env python3
"""
Error Utilities for Reference Checking

This module provides standardized error and warning creation functions
for reference checkers.
"""

import re
from typing import Dict, List, Any, Optional


def print_labeled_multiline(label: str, text: str) -> None:
    """
    Print a multi-line message with consistent label formatting.
    
    This function ensures consistent indentation for all error and warning messages,
    regardless of emoji width differences in the labels.
    
    Args:
        label: The label (e.g., "❌ Error", "⚠️  Warning")
        text: The multi-line text to print
    """
    prefix = f"      {label}: "
    lines = (text or "").splitlines() or [""]
    
    # Print the first line with the label prefix
    print(prefix + lines[0])
    
    # Print subsequent lines with fixed indentation to ensure consistency
    # Use fixed 19-character indentation to align regardless of emoji width
    fixed_indent = " " * 15
    for line in lines[1:]:
        print(fixed_indent + line)


def is_unverified_issue(issue: Dict[str, Any]) -> bool:
    """Return True when an error/warning/info entry represents unverified status."""
    return (
        issue.get('error_type') == 'unverified'
        or issue.get('warning_type') == 'unverified'
        or issue.get('info_type') == 'unverified'
    )


def is_note(issue: Dict[str, Any]) -> bool:
    """True for a remark on how a reference was read or matched.

    A note (``title_repaired_from_doi``, ``matched_by_locator``) is neither an
    issue nor a suggestion: it is shown with the reference and counted in no
    total, on every path.
    """
    return bool(issue.get('note')) and 'info_type' in issue


def apply_reference_updates(reference: Dict[str, Any], issues: Optional[List[Dict[str, Any]]]) -> None:
    """Write the fields a note changed (a title read from the DOI record) to *reference*.

    Verification updates the reference it is given. A caller that passed a
    copy uses this to bring its own reference up to date. Idempotent.
    """
    for issue in issues or []:
        if is_note(issue) and isinstance(issue.get('reference_updates'), dict):
            reference.update(issue['reference_updates'])


#: Fields of the ``possible_deposit_merge`` warning that name both works.
MERGE_FIELDS = ('doi_title', 'doi_url', 'doi_source', 'title_match_title', 'title_match_doi', 'title_match_url',
                'title_match_source')


def result_remarks(issues: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """What a result says besides its issues, for display.

    ``unverified_kind`` and ``unverified_reason`` (the kind of a "not found"
    and its sentence, None when there is none) and ``reference_notes``.
    """
    kind = next((issue for issue in issues or [] if issue.get('unverified_kind')), {})
    notes = []
    for issue in issues or []:
        if is_note(issue):
            note = {'code': issue['info_type'], 'text': issue.get('info_details') or ''}
            for key in ('original_title', 'matched_title'):
                if issue.get(key):
                    note[key] = issue[key]
            notes.append(note)
    return {
        'unverified_kind': kind.get('unverified_kind'),
        'unverified_reason': kind.get('unverified_reason'),
        'reference_notes': notes,
    }


def sort_issues_for_cli_display(issues: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return non-unverified issues in CLI display order: warnings, errors, information."""
    priority = {
        'warning_type': 0,
        'error_type': 1,
        'info_type': 2,
    }

    def sort_key(item):
        index, issue = item
        for key, rank in priority.items():
            if key in issue:
                return rank, index
        return len(priority), index

    display_items = [
        (index, issue)
        for index, issue in enumerate(issues or [])
        if not is_unverified_issue(issue)
    ]
    return [issue for _, issue in sorted(display_items, key=sort_key)]


def format_three_line_mismatch(mismatch_type: str, left: str, right: str) -> str:
    """
    Format a three-line mismatch message with fixed indentation.

    This creates a clean, consistently formatted mismatch message that separates
    the mismatch type from the values being compared:

    Example:
    Title mismatch:
           cited:  'Cited Title'
           actual: 'Correct Title'

    Args:
        mismatch_type: The type of mismatch (e.g., "Author 2 mismatch", "Title mismatch")
        left: The cited/incorrect value
        right: The correct value

    Returns:
        Three-line formatted mismatch message
    """
    # Ensure mismatch_type ends with a colon
    if not mismatch_type.endswith(":"):
        mismatch_type = mismatch_type.rstrip() + ":"
    
    # Use fixed indentation for labels, keeping detail column aligned
    label_indent = "       "  # 7 spaces to indent labels
    
    return f"{mismatch_type}\n{label_indent}cited:  {left}\n{label_indent}actual: {right}"


def format_title_mismatch(cited_title: str, verified_title: str) -> str:
    """
    Format a three-line title mismatch message.

    Output format:
    Title mismatch:
        'Cited Title'
    vs: 'Correct Title'
    """
    return format_three_line_mismatch("Title mismatch", cited_title, verified_title)


def format_year_mismatch(cited_year: int | str, correct_year: int | str) -> str:
    """
    Three-line year mismatch message.
    """
    return format_three_line_mismatch("Year mismatch", str(cited_year), str(correct_year))


def format_doi_mismatch(cited_doi: str, correct_doi: str) -> str:
    """
    Three-line DOI mismatch message.
    """
    return format_three_line_mismatch("DOI mismatch", str(cited_doi), str(correct_doi))

def create_author_error(error_details: str, correct_authors: List[Dict[str, str]]) -> Dict[str, str]:
    """
    Create a standardized author error dictionary.
    
    Args:
        error_details: Description of the author error
        correct_authors: List of correct author data from database
        
    Returns:
        Standardized error dictionary
    """
    return {
        'error_type': 'author',
        'error_details': error_details,
        'ref_authors_correct': ', '.join([author.get('name', '') for author in correct_authors])
    }


def create_year_warning(cited_year: int, correct_year: int) -> Dict[str, Any]:
    """
    Create a standardized year warning dictionary.
    
    Args:
        cited_year: Year as cited in the reference
        correct_year: Correct year from database
        
    Returns:
        Standardized warning dictionary
    """
    return {
        'warning_type': 'year',
        'warning_details': format_year_mismatch(cited_year, correct_year),
        'ref_year_correct': correct_year
    }


def create_year_missing_error(correct_year: int) -> Dict[str, Any]:
    """
    Create a standardized error for missing year in reference.
    
    Args:
        correct_year: Correct year from database
        
    Returns:
        Standardized error dictionary
    """
    return {
        'error_type': 'year',
        'error_details': f"Year missing: should include '{correct_year}'",
        'ref_year_correct': correct_year
    }


_ARXIV_VENUE_RE = re.compile(r'\b(arxiv|corr|preprint|biorxiv|medrxiv|ssrn)\b', re.IGNORECASE)


def known_version_years(record: Optional[Dict[str, Any]], cited_venue: Optional[str] = None) -> set:
    """Years under which the matched work is legitimately cited.

    An index stores ONE year per work, but a work usually exists in several
    dated versions (preprint, proceedings, journal issue, online-first).
    Semantic Scholar, for example, dates "Deep Residual Learning for Image
    Recognition" 2015 (the arXiv posting) although the record's venue is CVPR
    and its DOI is ``10.1109/cvpr.2016.90``.  Comparing the cited year with
    that single number reports a "year mismatch" for the correct citation of
    the published paper.  This collects every year the record itself gives
    evidence for:

    * the record year and the year of its ``publicationDate``;
    * the year of its arXiv identifier (``1512.03385`` -> 2015);
    * a year embedded in its publisher DOI (``cvpr.2016.90`` -> 2016);
    * for a work that has BOTH an arXiv identifier and a publication venue,
      the one or two years after the preprint year, when the citation names
      a publication venue -- the index keeps the preprint year for the
      published paper, whose year it does not record.

    The last rule trades a little recall for precision: a citation of such a
    paper that is one or two years too late is not reported.

    ``record`` is a Semantic-Scholar-shaped dict (``year``, ``publicationDate``,
    ``externalIds``, ``venue``); other shapes simply contribute fewer years.
    """
    years: set = set()
    if not isinstance(record, dict):
        return years

    def _add(value) -> None:
        try:
            year = int(str(value)[:4])
        except (TypeError, ValueError):
            return
        if 1500 <= year <= 2100:
            years.add(year)

    _add(record.get('year'))
    _add(record.get('publicationDate'))
    base_year = min(years) if years else None

    ext = record.get('externalIds') or {}
    arxiv_id = str(ext.get('ArXiv') or ext.get('arxiv') or '').strip()
    arxiv_year = None
    match = re.match(r'^(\d{2})(\d{2})\.\d{4,5}', arxiv_id) or re.match(r'^[a-z\-]+(?:\.[A-Za-z\-]+)?/(\d{2})(\d{2})\d{3}', arxiv_id)
    if match and 1 <= int(match.group(2)) <= 12:
        yy = int(match.group(1))
        arxiv_year = (1900 + yy) if yy >= 91 else (2000 + yy)
        years.add(arxiv_year)

    doi = str(ext.get('DOI') or ext.get('doi') or record.get('doi') or record.get('DOI') or '')
    if doi and '10.48550' not in doi and 'arxiv' not in doi.lower():
        suffix = doi.split('/', 1)[1] if '/' in doi else ''
        for token in re.findall(r'(?<![0-9])((?:19|20)[0-9]{2})(?![0-9])', suffix):
            doi_year = int(token)
            # Only a year next to the record's own year is a publication
            # year; anything else is an unrelated number in the suffix.
            if base_year is not None and 0 <= doi_year - base_year <= 3:
                years.add(doi_year)

    if arxiv_year is not None:
        record_venue = record.get('venue')
        if not record_venue and isinstance(record.get('publicationVenue'), dict):
            record_venue = record['publicationVenue'].get('name')
        if not record_venue and isinstance(record.get('journal'), dict):
            record_venue = record['journal'].get('name')
        record_venue = str(record_venue or '').strip()
        cited_venue = str(cited_venue or '').strip()
        published = bool(record_venue) and not _ARXIV_VENUE_RE.search(record_venue)
        cited_published = bool(cited_venue) and not _ARXIV_VENUE_RE.search(cited_venue)
        if published and cited_published:
            years.update({arxiv_year + 1, arxiv_year + 2})

    return years


def validate_year(cited_year: Optional[int], paper_year: Optional[int],
                  year_tolerance: int = 1, use_flexible_validation: bool = False,
                  context: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """
    Validate year field and return appropriate warning if needed.
    
    This function handles:
    - Year mismatch (with configurable tolerance)
    - Missing year in reference
    
    Args:
        cited_year: Year as cited in the reference (may be None)
        paper_year: Correct year from database/API (may be None)
        year_tolerance: Maximum allowed difference between years (default 1)
        use_flexible_validation: If True, use is_year_substantially_different for more context-aware checking
        context: Optional context dict for flexible validation (e.g., {'arxiv_match': True})
        
    Returns:
        Warning dictionary if year issue found, None otherwise
    """
    if not paper_year:
        # Can't validate without a known correct year
        return None

    # Version-aware comparison: when the caller passes the matched record,
    # a cited year that equals ANY dated version of that work (preprint,
    # proceedings, DOI year) is correct, whatever single year the index
    # chose to store.
    _record = (context or {}).get('record')
    if cited_year and _record is not None:
        try:
            if int(cited_year) in known_version_years(_record, (context or {}).get('cited_venue')):
                return None
        except (TypeError, ValueError):
            pass

    # DOI-year corroboration: if the reference's own DOI embeds the CITED year
    # as a delimited token (e.g. Elsevier '10.1016/j.ijsu.2014.07.014' for a
    # 2014 citation), the citation is self-consistent and a differing database
    # year is the outlier (Semantic Scholar / OpenAlex metadata is sometimes
    # wrong). Suppress the mismatch in that case to avoid a false warning.
    if cited_year and paper_year and abs(int(cited_year) - int(paper_year)) > year_tolerance:
        _cited_doi = (context or {}).get('cited_doi') or (context or {}).get('doi')
        if _cited_doi:
            import re as _re
            if _re.search(r'(?<!\d)%d(?!\d)' % int(cited_year), str(_cited_doi)):
                return None

    if cited_year and paper_year:
        try:
            _year_gap = abs(int(cited_year) - int(paper_year))
        except (TypeError, ValueError):
            _year_gap = None
        if _year_gap is not None and _year_gap <= year_tolerance:
            # Same +/-1 rule for every source: a one-year gap is usually
            # preprint vs publication or online-first vs print.
            return None
        if use_flexible_validation:
            # Use the more sophisticated validation from text_utils
            from refchecker.utils.text_utils import is_year_substantially_different
            is_different, warning_message = is_year_substantially_different(
                cited_year, paper_year, context or {}
            )
            if is_different and warning_message:
                return create_year_warning(cited_year, paper_year)
        else:
            # Simple tolerance-based validation
            if abs(cited_year - paper_year) > year_tolerance:
                return create_year_warning(cited_year, paper_year)
    elif not cited_year and paper_year:
        # Reference is missing a year but paper has one
        return create_year_missing_error(paper_year)
    
    return None


def create_doi_error(cited_doi: str, correct_doi: str) -> Optional[Dict[str, str]]:
    """
    Create a standardized DOI error or warning dictionary.
    
    If the cited DOI resolves (is valid), this returns a warning instead of an error,
    since papers can have multiple valid DOIs (e.g., arXiv DOI vs conference DOI).
    
    Args:
        cited_doi: DOI as cited in the reference
        correct_doi: Correct DOI from database
        
    Returns:
        Standardized error/warning dictionary if DOIs differ, None if they match after cleaning
    """
    from refchecker.utils.doi_utils import validate_doi_resolves, compare_dois
    
    # Use compare_dois which handles normalization (case, prefixes, trailing punctuation)
    if compare_dois(cited_doi, correct_doi):
        return None
    
    # DOIs are different - determine if this should be error or warning
    # If cited DOI resolves, it's likely a valid alternate DOI
    # Treat as warning instead of error
    if validate_doi_resolves(cited_doi):
        return {
            'warning_type': 'doi',
            'warning_details': format_doi_mismatch(cited_doi, correct_doi),
            'ref_doi_correct': correct_doi
        }
    else:
        return {
            'error_type': 'doi',
            'error_details': format_doi_mismatch(cited_doi, correct_doi),
            'ref_doi_correct': correct_doi
        }


def create_title_error(error_details: str, correct_title: str) -> Dict[str, str]:
    """
    Create a standardized title error dictionary.
    
    Args:
        error_details: Description of the title error
        correct_title: Correct title from database
        
    Returns:
        Standardized error dictionary
    """
    return {
        'error_type': 'title',
        'error_details': error_details,
        'ref_title_correct': correct_title
    }


def clean_venue_for_comparison(venue: str) -> str:
    """
    Clean venue name for display in warnings using the shared normalization logic.
    
    Args:
        venue: Raw venue string
        
    Returns:
        Cleaned venue name suitable for display
    """
    from refchecker.utils.text_utils import normalize_venue_for_display
    return normalize_venue_for_display(venue)


def format_missing_venue(correct_venue: str) -> str:
    """
    Format a missing venue message with only the actual value.
    """
    # Only show the actual venue with indented label
    label_indent = "       "  # 7 spaces to indent labels
    return f"Missing venue:\n{label_indent}actual: {correct_venue}"


def create_venue_warning(cited_venue: str, correct_venue: str) -> Dict[str, str]:
    """
    Create a standardized venue warning dictionary.
    
    Args:
        cited_venue: Venue as cited in the reference
        correct_venue: Correct venue from database
        
    Returns:
        Standardized warning dictionary
    """
    # Clean both venues for display in the warning
    clean_cited = clean_venue_for_comparison(cited_venue)
    clean_correct = clean_venue_for_comparison(correct_venue)

    # If cited venue cleans to empty, treat as missing venue instead of mismatch
    if not clean_cited and clean_correct:
        # Incompleteness, not a factual error: citing a paper by its preprint
        # (no venue) is normal practice, unlike citing the wrong venue.
        return {
            'warning_type': 'venue',
            'warning_details': format_missing_venue(clean_correct),
            'ref_venue_correct': correct_venue
        }

    return {
        'warning_type': 'venue',
        'warning_details': format_three_line_mismatch("Venue mismatch", clean_cited, clean_correct),
        'ref_venue_correct': correct_venue
    }


def format_venue_mismatch(cited_venue: str, verified_venue: str) -> str:
    """
    Format a three-line venue mismatch message with cleaned venue names.
    """
    clean_cited = clean_venue_for_comparison(cited_venue)
    clean_verified = clean_venue_for_comparison(verified_venue)
    return format_three_line_mismatch("Venue mismatch", clean_cited, clean_verified)


def create_url_error(error_details: str, correct_url: Optional[str] = None) -> Dict[str, str]:
    """
    Create a standardized URL error dictionary.
    
    Args:
        error_details: Description of the URL error
        correct_url: Correct URL from database (optional)
        
    Returns:
        Standardized error dictionary
    """
    error_dict = {
        'error_type': 'url',
        'error_details': error_details
    }
    
    if correct_url:
        error_dict['ref_url_correct'] = correct_url
    
    return error_dict


def create_generic_error(error_type: str, error_details: str, **kwargs) -> Dict[str, Any]:
    """
    Create a generic error dictionary with custom fields.
    
    Args:
        error_type: Type of error (e.g., 'author', 'doi', 'title')
        error_details: Description of the error
        **kwargs: Additional fields to include in the error dictionary
        
    Returns:
        Standardized error dictionary
    """
    error_dict = {
        'error_type': error_type,
        'error_details': error_details
    }
    
    error_dict.update(kwargs)
    return error_dict


def create_generic_warning(warning_type: str, warning_details: str, **kwargs) -> Dict[str, Any]:
    """
    Create a generic warning dictionary with custom fields.
    
    Args:
        warning_type: Type of warning (e.g., 'year', 'venue')
        warning_details: Description of the warning
        **kwargs: Additional fields to include in the warning dictionary
        
    Returns:
        Standardized warning dictionary
    """
    warning_dict = {
        'warning_type': warning_type,
        'warning_details': warning_details
    }
    
    warning_dict.update(kwargs)
    return warning_dict


def create_generic_info(info_type: str, info_details: str, **kwargs) -> Dict[str, Any]:
    """
    Create a generic info dictionary with custom fields.
    
    Args:
        info_type: Type of info (e.g., 'url')
        info_details: Description of the information
        **kwargs: Additional fields to include in the info dictionary
        
    Returns:
        Standardized info dictionary
    """
    info_dict = {
        'info_type': info_type,
        'info_details': info_details
    }
    
    info_dict.update(kwargs)
    return info_dict


def create_info_message(reference, reason, arxiv_url=None):
    """Create a standardized info message structure."""
    info_msg = {
        'info_type': 'arxiv_url_available',
        'reference': reference,
        'reason': reason
    }
    if arxiv_url:
        info_msg['arxiv_url'] = arxiv_url
    return info_msg


def format_author_mismatch(author_number: int, cited_author: str, correct_author: str) -> str:
    """
    Format a three-line author mismatch message.
    
    Args:
        author_number: The author position (1-based)
        cited_author: The cited author name
        correct_author: The correct author name
        
    Returns:
        Formatted three-line author mismatch message
    """
    return format_three_line_mismatch(f"Author {author_number} mismatch", cited_author, correct_author)


def format_first_author_mismatch(cited_author: str, correct_author: str) -> str:
    """
    Format a three-line first author mismatch message.
    
    Args:
        cited_author: The cited first author name
        correct_author: The correct first author name
        
    Returns:
        Formatted three-line first author mismatch message
    """
    return format_three_line_mismatch("First author mismatch", cited_author, correct_author)


def format_author_count_mismatch(cited_count: int, correct_count: int, cited_authors: list, correct_authors: list) -> str:
    """
    Format an author count mismatch message showing all cited and correct authors.
    
    Args:
        cited_count: Number of cited authors
        correct_count: Number of correct authors  
        cited_authors: List of cited author names
        correct_authors: List of correct author names
        
    Returns:
        Formatted multi-line author count mismatch message
    """
    # Create the header with count information
    header = f"Author count mismatch: {cited_count} cited vs {correct_count} correct"
    
    # Format author lists
    cited_list = ", ".join(cited_authors) if cited_authors else "None"
    correct_list = ", ".join(correct_authors) if correct_authors else "None"
    
    # Use the same format as other mismatches
    return format_three_line_mismatch(header, cited_list, correct_list)


def format_no_matching_authors(cited_authors: list, correct_authors: list) -> str:
    """
    Format an author mismatch message for zero-overlap author lists.

    Args:
        cited_authors: List of cited author names
        correct_authors: List of correct author names

    Returns:
        Formatted multi-line no-matching-authors message
    """
    cited_list = ", ".join(cited_authors) if cited_authors else "None"
    correct_list = ", ".join(correct_authors) if correct_authors else "None"
    return format_three_line_mismatch("no matching authors", cited_list, correct_list)


def format_authors_list(authors: List[Dict[str, str]]) -> str:
    """
    Format a list of author dictionaries into a readable string.
    
    Args:
        authors: List of author data dictionaries
        
    Returns:
        Formatted authors string
    """
    if not authors:
        return ""
    
    return ', '.join([author.get('name', '') for author in authors])


def validate_error_dict(error_dict: Dict[str, Any], required_fields: List[str]) -> bool:
    """
    Validate that an error dictionary contains all required fields.
    
    Args:
        error_dict: Error dictionary to validate
        required_fields: List of required field names
        
    Returns:
        True if all required fields are present, False otherwise
    """
    return all(field in error_dict for field in required_fields)

# ---------------------------------------------------------------------------
# Severity policy shared by every path (CLI, WebUI, bulk)
#
# * A cited year later than the current year is an error, not a warning.
# * A venue mismatch is an error when both venues are the same kind
#   (journal vs journal, conference vs conference). It stays a warning when
#   one side is a preprint server or a book series / publisher container, or
#   when a conference paper is matched to its journal version.
# ---------------------------------------------------------------------------

_PREPRINT_VENUE_RE = re.compile(
    r'\b(arxiv|biorxiv|medrxiv|chemrxiv|psyarxiv|techrxiv|ssrn|research\s*square|'
    r'preprints?(\.org)?|corr|osf)\b', re.I)
_CONTAINER_VENUE_RE = re.compile(
    r'\b(e-?books?|lecture\s+notes|book\s+series|series\s+in|studies\s+in|'
    r'informatik\s+aktuell|communications\s+in\s+computer|advances\s+in\s+intelligent|'
    r'handbook|encyclopedia|press|publishing|publishers?|springer|elsevier|wiley|'
    r'routledge|world\s+scientific|chapman|crc)\b', re.I)
_JOURNAL_PROCEEDINGS_RE = re.compile(
    r'proceedings\s+of\s+the\s+(national\s+academy|ieee\b|royal\s+society|vldb\s+endowment|'
    r'american\s+mathematical|london\s+mathematical|aristotelian)|\bpnas\b|\bpvldb\b', re.I)
_CONFERENCE_VENUE_RE = re.compile(
    r'\b(conference|conf\.|proceedings|proc\.|symposium|symp\.|workshop|congress|'
    r'colloquium|summit|neural\s+information\s+processing\s+systems|learning\s+representations|'
    r'neurips|nips|iclr|icml|cvpr|iccv|eccv|acl|emnlp|naacl(-hlt)?|coling|eacl|aaai|ijcai|kdd|'
    r'sigir|sigmod|sigcomm|siggraph|chi|uist|icra|iros|interspeech|icassp|miccai|osdi|sosp|'
    r'nsdi|usenix|ndss|isca|pldi|popl|focs|stoc|soda|colt|aistats|uai|wacv|bmvc|www|wsdm|'
    r'recsys|cikm|icde|icse|fse|ase)\b', re.I)


def classify_venue_kind(venue: Optional[str]) -> Optional[str]:
    """Return 'preprint', 'container', 'conference', 'journal' or None."""
    if not venue or not str(venue).strip():
        return None
    import html as _html
    text = _html.unescape(str(venue))
    if _PREPRINT_VENUE_RE.search(text):
        return 'preprint'
    if _JOURNAL_PROCEEDINGS_RE.search(text):
        return 'journal'
    if _CONFERENCE_VENUE_RE.search(text):
        return 'conference'
    if _CONTAINER_VENUE_RE.search(text):
        return 'container'
    return 'journal'


def _cited_year(reference: Dict[str, Any]) -> Optional[int]:
    try:
        return int(str(reference.get('year') or '').strip()[:4])
    except (TypeError, ValueError):
        return None


_SPELLING_VARIANTS = (
    (r'[µμ]m\b', 'micron'),      # µm / μm
    (r'\bmicrons?\b', 'micron'),
    (r'\bmicrometers?\b|\bmicrometres?\b', 'micron'),
    (r'our\b', 'or'),                      # colour / color, tumour / tumor
    (r'(?<=[a-z])is(e|es|ed|ing|ation|ations)\b', r'iz\1'),  # randomise / randomize
    (r'(?<=[a-z])ys(e|es|ed|ing)\b', r'yz\1'),             # analyse / analyze
    (r'(?<=[a-z])tre(s?)\b', r'ter\1'),    # centre / center
    (r'ae', 'e'), (r'oe', 'e'),            # haemorrhage / hemorrhage, oesophagus
    (r'\band\b', '&'),
)


def is_spelling_only_title_difference(cited_title: Optional[str], correct_title: Optional[str]) -> bool:
    """True when two titles differ only in case, diacritics, punctuation and
    symbols, or British/American and unit spellings ('Colour' / 'Color',
    'micron' / 'μm', a record in capitals)."""
    if not cited_title or not correct_title:
        return False
    import html as _html
    import unicodedata as _ud

    def _norm(text: str) -> str:
        text = _html.unescape(str(text)).lower()
        for pattern, repl in _SPELLING_VARIANTS:
            text = re.sub(pattern, repl, text)
        text = _ud.normalize('NFKD', text)
        text = ''.join(ch for ch in text if not _ud.combining(ch))
        return re.sub(r'[^a-z0-9&]', '', text)

    a, b = _norm(cited_title), _norm(correct_title)
    return bool(a) and a == b


def apply_severity_policy(errors: Optional[List[Dict[str, Any]]],
                          reference: Optional[Dict[str, Any]]) -> Optional[List[Dict[str, Any]]]:
    """Promote year and venue warnings that are clear factual errors, and mark
    title errors that are only spelling variants as ``minor`` (they stay
    errors; the flag lets reports separate them).

    Idempotent; returns the same list object (modified in place) or None.
    """
    if not errors or not reference:
        return errors
    for item in errors:
        if (isinstance(item, dict) and item.get('error_type') == 'title'
                and is_spelling_only_title_difference(reference.get('title'), item.get('ref_title_correct'))):
            item['minor'] = True
    import datetime as _dt
    this_year = _dt.date.today().year
    cited_year = _cited_year(reference)
    cited_venue = reference.get('journal') or reference.get('venue') or ''
    for i, item in enumerate(errors):
        if not isinstance(item, dict):
            continue
        kind = item.get('warning_type')
        if kind == 'year' and cited_year and cited_year > this_year:
            promoted = {k: v for k, v in item.items() if k not in ('warning_type', 'warning_details')}
            promoted['error_type'] = 'year'
            promoted['error_details'] = (
                f"{item.get('warning_details') or 'Year mismatch'} "
                f"(cited year {cited_year} is in the future)"
            )
            errors[i] = promoted
        elif kind == 'venue':
            correct_venue = item.get('ref_venue_correct') or ''
            if not clean_venue_for_comparison(cited_venue) or not correct_venue:
                continue  # missing venue stays a warning
            k1, k2 = classify_venue_kind(cited_venue), classify_venue_kind(correct_venue)
            if k1 == k2 and k1 in ('journal', 'conference'):
                promoted = {k: v for k, v in item.items() if k not in ('warning_type', 'warning_details')}
                promoted['error_type'] = 'venue'
                promoted['error_details'] = item.get('warning_details') or 'Venue mismatch'
                errors[i] = promoted
    return errors
