"""Per-reference research export, summaries and run manifest.

The standard report lists only references that have a problem. Corpus audits
need the opposite: one row for *every* reference, with the evidence that
produced its verdict, so rates have a denominator and unflagged references
can be sampled for false-negative checks.

Everything here is shared core: the row schema is built from the same
``(reference, errors, url, verified_data)`` tuples every path produces, so the
CLI, the bulk runner and any future WebUI export agree by construction.

Outcome model (``outcome`` column)
----------------------------------
``verified``
    A source returned a record that the checker accepted as this work. The
    reference may still carry metadata errors (see ``error_codes``).
``not_found``
    Every source that was asked answered, and none had the work.
``indeterminate``
    No match, and at least one source could not be asked (rate limit,
    timeout, outage) or nothing could be asked at all. A failed lookup is
    never evidence that a work does not exist.
``not_checked``
    The reference was not sent for verification (e.g. a bare URL).
``not_a_public_work``
    The citation describes something that was never published (a personal
    communication, unpublished data, data on file, an approval letter). Not
    searched, not flagged.
``not_indexed_expected``
    Every source that was asked answered and none had the work, but the
    citation has a feature of works these sources often do not hold (see
    ``outcome_reason``). It is still a candidate for review: a fabricated
    citation can carry the same feature. Schema 5 counted it, and
    ``not_a_public_work``, as ``not_found``.

Per-source answers (``source_answers`` column)
----------------------------------------------
Every source the checker considered is listed with what it returned:
``matched``, ``found``, ``negative``, ``failed(<reason>)``,
``not_applicable(<reason>)`` or ``skipped(<reason>)`` (see
``refchecker.utils.source_trace``). Only ``negative`` answers count toward
``n_sources_negative``; only ``failed`` answers make a reference
indeterminate; sources that were not applicable or skipped count as
neither. By construction ``n_sources_negative <= len(sources_queried) -
len(sources_failed)``.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import logging
import os
import re
import subprocess
import threading
import uuid
import time
from collections import Counter, defaultdict
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from refchecker.core.place_check import (
    JOURNAL_COLUMNS, PLACE_COLUMNS, PLACE_NOTE_CODES, columns_for as place_columns_for, count_by_journal,
)
from refchecker.core.run_control import REASON_CANCELLED
from refchecker.core.run_progress import CALLBACK_SECONDS, LINE_SECONDS, RunProgress, Throughput, format_eta
from refchecker.utils.source_trace import (
    DOMAIN_LIMITED_SOURCES,
    STATE_FAILED,
    STATE_NEGATIVE,
    answers_from_trace,
    called_sources,
    count_states,
    counted_negative_sources,
    failed_sources,
    format_queries,
    format_source_answers,
    negative_sources,
)
from refchecker.utils.doi_title_repair import restore_parsed_fields
from refchecker.utils.extraction_status import (
    EXIT_CODE_INTERRUPTED,
    EXIT_CODE_OK,
    EXIT_CODE_PARTIAL_FAILURE,
    EXIT_CODE_STOPPED,
    EXTRACTION_FAILED_STATUS,
    describe_extraction_failure,
    run_exit_code,
)

logger = logging.getLogger(__name__)

# 3: source_answers and n_sources_negative_counted columns; sources_queried
#    lists only sources actually called; grey-literature reference types.
# 4: ref_volume, ref_first_page, pre_indexing_era, ref_doi_source and the
#    occupied-locator columns (locator_*).
# 5: source_queries (each source's queries and hit counts) and the
#    near-miss diagnostics (near_miss_*) for unmatched references.
# 6: outcomes not_a_public_work and not_indexed_expected (outcome_reason),
#    titles read from the DOI record (title_*), matched_by, the second work
#    of a possible deposit merge (merge_*), locator_same_first_author.
# 7: place_* (what stands at the cited page and DOI, and whether that could
#    be tested), author_near_miss*, ref_issue, and PREFIX.journals.csv.
#    Repeated entries are kept (repeats_ref_index, n_repeated_references);
#    n_duplicates_removed is always 0.
# 8: list_source and list_retrieved, for a reference list the user supplied.
SCHEMA_VERSION = 8
#: Cited years before routine MEDLINE indexing (1966): a database negative is
#: weak evidence for them (``pre_indexing_era``).
PRE_INDEXING_YEAR = 1966
#: While a run is going, the manifest is rewritten at most this often, so a
#: session that is killed still records its counts and API calls.
MANIFEST_REFRESH_SECONDS = 60.0
#: --retry-indeterminate: a progress line on stderr at most this often, and
#: the partial result written to the export (and manifest) at most this often,
#: so a pass stopped part-way keeps what it re-verified.
RETRY_PROGRESS_SECONDS = 15.0
RETRY_CHECKPOINT_SECONDS = 120.0

OUTCOME_VERIFIED = 'verified'
OUTCOME_NOT_FOUND = 'not_found'
OUTCOME_INDETERMINATE = 'indeterminate'
OUTCOME_NOT_CHECKED = 'not_checked'
OUTCOME_NOT_PUBLIC = 'not_a_public_work'
OUTCOME_NOT_INDEXED = 'not_indexed_expected'
#: Every source that was asked answered, and none had the work.
UNMATCHED_OUTCOMES = frozenset({OUTCOME_NOT_FOUND, OUTCOME_NOT_INDEXED})

STAGE_DETERMINISTIC = 'deterministic'
STAGE_LLM = 'llm'
STAGE_WEB_SEARCH = 'llm_web_search'

REFERENCE_TYPES = (
    'paper', 'book', 'thesis', 'dataset', 'software', 'web', 'standard', 'report',
    'meeting_abstract', 'guideline', 'instructions_for_use', 'regulatory', 'trial_registration', 'other',
)
# Types counted in the "academic-paper-like" denominator.
ACADEMIC_TYPES = frozenset({'paper', 'thesis'})

PAPER_STATUS_OK = 'ok'
# Shared with the CLI/bulk/WebUI reports (refchecker.utils.extraction_status).
PAPER_STATUS_NO_REFERENCES = EXTRACTION_FAILED_STATUS
PAPER_STATUS_FAILED = 'failed'

#: --retry-failed modes: 'all' re-runs every failed or reference-less paper;
#: 'transient' only those whose failure reason says a source was throttled or
#: unreachable (a missing reference list is deterministic and would fail again).
RETRY_FAILED_MODES = ('all', 'transient')
TRANSIENT_FAILURE_PREFIXES = ('rate_limited:', 'source_unavailable:')


def normalize_retry_failed(value: Any) -> str:
    """'' (off), 'all' or 'transient' from a CLI value, form value or bool."""
    if value is None or value is False:
        return ''
    if value is True:
        return 'all'
    text = str(value).strip().lower()
    if text in RETRY_FAILED_MODES:
        return text
    if text in ('', '0', 'false', 'no', 'off', 'none'):
        return ''
    if text in ('1', 'true', 'yes', 'on'):
        return 'all'
    raise ValueError(f"--retry-failed: expected one of {', '.join(RETRY_FAILED_MODES)}, got {value!r}")


def is_transient_failure(reason: Optional[str]) -> bool:
    """True when a paper's failure reason names throttling or an unreachable source."""
    return (reason or '').strip().startswith(TRANSIENT_FAILURE_PREFIXES)

REFERENCE_COLUMNS = [
    'schema_version', 'paper_id', 'input_spec', 'paper_title', 'paper_year', 'paper_venue', 'paper_url',
    'extraction_method', 'list_source', 'list_retrieved', 'extraction_confidence', 'ref_index', 'repeats_ref_index', 'raw_text', 'ref_title', 'ref_authors', 'ref_year', 'ref_venue',
    'ref_doi', 'ref_arxiv_id', 'ref_url', 'ref_volume', 'ref_issue', 'ref_first_page', 'reference_type', 'academic_like',
    'pre_indexing_era',
    'outcome', 'outcome_reason', 'outcome_reason_text', 'verdict', 'error_codes', 'minor_error_codes', 'warning_codes', 'info_codes', 'error_details',
    'matched_source', 'matched_id', 'matched_url', 'matched_title', 'matched_authors', 'matched_year',
    'matched_venue', 'matched_by', 'verified_by', 'ref_doi_source',
    'title_as_parsed', 'title_repaired_from_doi', 'title_repair_doi', 'title_repair_match', 'title_repair_similarity',
    'merge_title', 'merge_doi', 'merge_source',
    'title_similarity', 'author_match', 'first_author_match', 'year_delta',
    'sources_queried', 'sources_failed', 'n_sources_negative', 'n_sources_negative_counted', 'source_answers', 'source_queries',
    'near_miss_source', 'near_miss_title', 'near_miss_id', 'near_miss_title_similarity', 'near_miss_agree',
    'near_miss_conflict',
    'hallucination_verdict', 'hallucination_explanation', 'deciding_stage', 'evidence_url',
    'locator_check', 'locator_occupied_by_title', 'locator_occupied_by_doi', 'locator_title_similarity',
    'locator_same_first_author', 'locator_source',
    'locator_query',
    'flagged', 'flag_basis', 'from_cache', 'checked_at',
] + PLACE_COLUMNS

PAPER_COLUMNS = [
    'paper_id', 'input_spec', 'spec_type', 'status', 'failure_reason', 'paper_title', 'paper_year',
    'paper_venue', 'paper_url', 'extraction_method', 'list_source', 'list_retrieved', 'extraction_notes',
    'n_references', 'n_academic_like', 'n_low_confidence', 'n_verified', 'n_not_found', 'n_indeterminate', 'n_not_checked',
    'n_not_a_public_work', 'n_not_indexed_expected',
    'n_with_errors', 'n_flagged', 'n_flagged_academic_like', 'n_repeated_references', 'elapsed_seconds',
    'completed_at',
]


# ---------------------------------------------------------------------------
# Classification helpers
# ---------------------------------------------------------------------------

_SOFTWARE_HOSTS = ('github.com', 'gitlab.com', 'bitbucket.org', 'pypi.org', 'cran.r-project.org',
                   'npmjs.com', 'sourceforge.net', 'crates.io', 'bioconductor.org')
_DATASET_HOSTS = ('zenodo.org', 'figshare.com', 'kaggle.com', 'huggingface.co/datasets', 'osf.io',
                  'datadryad.org', 'dataverse', 'ncbi.nlm.nih.gov/geo', 'physionet.org')
_DATASET_DOI_PREFIXES = ('10.5281/zenodo', '10.6084/m9.figshare', '10.5061/dryad', '10.7910/dvn', '10.17605/osf')
_STANDARD_RE = re.compile(r'\b(RFC\s?\d{3,5}|ISO(/IEC)?\s?\d{3,6}|IEEE\s+Std\.?|NIST\s+(SP|FIPS)|FIPS\s+(PUB\s+)?\d+|ANSI\s|W3C\s+Recommendation|ITU-T|ECMA-\d+)', re.IGNORECASE)
_THESIS_RE = re.compile(r"\b(ph\.?\s?d\.?\s+(thesis|dissertation)|doctoral\s+(thesis|dissertation)|master'?s?\s+thesis|m\.?sc\.?\s+thesis|dissertation|habilitation)\b", re.IGNORECASE)
_REPORT_RE = re.compile(r'\b(technical\s+report|tech\.?\s+rep\.?|white\s?paper|working\s+paper|research\s+report|\bTR-\d+)\b', re.IGNORECASE)
_BOOK_PUBLISHER_RE = re.compile(r"\b(springer|wiley|elsevier|cambridge\s+university\s+press|oxford\s+university\s+press|mit\s+press|crc\s+press|addison[- ]wesley|morgan\s+kaufmann|o'reilly|prentice\s+hall|academic\s+press|pearson|mcgraw[- ]hill|routledge|sage\s+publications|university\s+press)\b", re.IGNORECASE)
_BOOK_PUBLISHER_RE_MEDICAL = re.compile(
    r"\b(saunders|mosby|thieme|lippincott|churchill\s+livingstone|karger|blackwell|williams\s*(?:&|and)\s*wilkins|"
    r"raven\s+press|year\s+book|butterworth|hodder|edward\s+arnold|grune\s*(?:&|and)\s*stratton|appleton)\b",
    re.IGNORECASE,
)
# Grey literature: works that are mostly absent from bibliographic indexes.
_TRIAL_REGISTRATION_RE = re.compile(
    r'\b(NCT\d{8}|ISRCTN\d{6,}|EudraCT\s*(?:number\s*)?\d{4}-\d{6}|ACTRN\d{14}|ChiCTR[-\w]*\d{6,}|DRKS\d{8}|'
    r'CTRI/\d{4}/\d+)\b',
    re.IGNORECASE,
)
_TRIAL_REGISTRY_HOST_RE = re.compile(r'clinicaltrials\.gov|isrctn\.com|clinicaltrialsregister\.eu|anzctr\.org|chictr\.org', re.IGNORECASE)
_REGULATORY_STRONG_RE = re.compile(
    r'(\b510\s*\(\s*k\s*\)|\bMAUDE\b|\bpremarket\s+(?:notification|approval)|\bde\s+novo\s+(?:request|classification)|'
    r'\bsafety\s+communication\b|\bfield\s+safety\s+notice\b|\bdevice\s+recall\b|\bFederal\s+Register\b|'
    r'\bCode\s+of\s+Federal\s+Regulations\b|\b21\s*CFR\b|\bsummary\s+of\s+safety\s+and\s+effectiveness\b|'
    r'\bmedical\s+device\s+reporting\b|\bEuropean\s+Public\s+Assessment\s+Report\b)',
    re.IGNORECASE,
)
_REGULATORY_AGENCY_RE = re.compile(
    r'(\bFDA\b|Food\s+and\s+Drug\s+Administration|\bEMA\b|European\s+Medicines\s+Agency|\bMHRA\b|'
    r'Medicines\s+and\s+Healthcare\s+products\s+Regulatory\s+Agency|Health\s+Canada|\bPMDA\b|\bTGA\b|'
    r'Therapeutic\s+Goods\s+Administration|Center\s+for\s+Devices\s+and\s+Radiological\s+Health|\bCDRH\b)',
    re.IGNORECASE,
)
_REGULATORY_HOST_RE = re.compile(r'(fda\.gov|accessdata\.fda|ema\.europa\.eu|gov\.uk/drug-device|tga\.gov\.au|canada\.ca)', re.IGNORECASE)
_IFU_RE = re.compile(
    r"(\binstructions?\s+for\s+use\b|\bIFU\b|\bpackage\s+insert\b|\bprescribing\s+information\b|"
    r"\b(?:user|operator'?s?|owner'?s?|service|technical|reference)\s+manual\b|\bproduct\s+(?:brochure|information|insert|"
    r"monograph|labell?ing)\b|\bdirections\s+for\s+use\b|\btechnical\s+data\s+sheet\b)",
    re.IGNORECASE,
)
_ABSTRACT_MARKER_RE = re.compile(
    r'(\[\s*abstract\s*\]|\(\s*abstract\s*\)|\babstract\s*(?:no\.?|number|#)\s*\w+|\bmeeting\s+abstracts?\b|'
    r'\babstracts?\s+(?:of|from)\s+the\b|\bposter\s+(?:presentation|session|abstract)\b|\boral\s+presentation\b|'
    r'\bpresented\s+at\s+the\b|\bscientific\s+(?:meeting|sessions?)\s+abstracts?\b|\babstract\s+book\b)',
    re.IGNORECASE,
)
_SUPPLEMENT_RE = re.compile(r'\bsuppl(?:ement)?\b\.?', re.IGNORECASE)
# A trailing "Abstract." label, as some styles append to a cited abstract.
_TRAILING_ABSTRACT_RE = re.compile(r'[.;,]\s*\(?abstract\)?\s*(?:[.;]|$)', re.IGNORECASE)
# A meeting named as the venue, with no journal: "RSNA Scientific Assembly",
# "Annual Scientific Meeting", "CIRSE Annual Congress", "Scientific Sessions".
_MEETING_VENUE_RE = re.compile(
    r'\b(?:scientific\s+assembly|(?:annual\s+)?scientific\s+(?:meeting|sessions?|congress)|annual\s+(?:congress|convention)|'
    r'annual\s+meeting\s+of\s+the\s+(?!association\s+for\s+computational|cognitive\s+science)[\w\s]{0,60}?(?:society|association|college|academy))\b',
    re.IGNORECASE,
)
# A supplement given in the issue position, "62(Suppl 1):" or "23(3 Suppl):",
# rather than a journal whose title contains "Suppl".
_ISSUE_SUPPLEMENT_RE = re.compile(r'\b\d+\s*\(\s*[^)]*\bsuppl(?:ement)?\b[^)]*\)\s*:', re.IGNORECASE)
# Abstract-book paging inside such a supplement: A-pages ("1234A", "A123")
# or numbered abstract locators ("ehz745.0123").
_ABSTRACT_PAGE_RE = re.compile(r':\s*(?:\d{1,5}A|A\d{1,5}|[a-z]{2,4}\d{2,5}\.\d{2,5})\b')
# The RSNA programme issue of Radiology, cited as volume "(P)".
_PROGRAM_ISSUE_RE = re.compile(r'\b\d+\s*\(\s*P\s*\)\s*:')
# Official public-health and statistics bodies as authors or publishers.
_PUBLIC_BODY_RE = re.compile(
    r'(\bCenters?\s+for\s+Disease\s+Control\b|\bNational\s+Institute\s+for\s+(?:Health\s+and\s+)?(?:Care|Clinical)\s+Excellence\b|'
    r'\bAgency\s+for\s+Healthcare\s+Research\s+and\s+Quality\b|\bAHRQ\b|\bWorld\s+Health\s+Organi[sz]ation\b|'
    r'\bDepartment\s+of\s+Health\b|\bMinistry\s+of\s+Health\b|\bPublic\s+Health\s+(?:England|Agency)\b|'
    r'\bEuropean\s+Centre\s+for\s+Disease\b|\bOffice\s+for\s+National\s+Statistics\b|\bCensus\s+Bureau\b|'
    r'\bCenters\s+for\s+Medicare\b|\bInstitute\s+of\s+Medicine\b|\bNational\s+Academies\b|\bNational\s+Center\s+for\s+Health\s+Statistics\b)'
)
# Their acronyms, trusted only as the corporate author or the publisher
# ("London: NICE; 2017"), since "NICE" also names methods and models.
_PUBLIC_BODY_ACRONYM_RE = re.compile(r'^\s*(?:CDC|NICE|AHRQ|WHO|NCHS|ECDC|CMS)\b|:\s*(?:CDC|NICE|AHRQ|WHO)\s*[;,]')
_PUBLIC_BODY_HOST_RE = re.compile(r'(apps\.who\.int/iris|who\.int/publications|cdc\.gov|nice\.org\.uk|ahrq\.gov)', re.IGNORECASE)
# Numbered guidance and report series of those bodies.
_GUIDANCE_SERIES_RE = re.compile(
    r'\b(?:interventional\s+procedures?|technology\s+appraisal|diagnostics|medical\s+technologies)\s+guidance\b|'
    r'\[(?:IPG|TA|NG|CG|DG|MTG)\d{1,4}\]|\b(?:AHRQ\s+)?Publication\s+No\.',
    re.IGNORECASE,
)
# Court opinions: "A v. B, 509 U.S. 579 (1993)" or "(9th Cir. 1997)".
_LEGAL_CASE_RE = re.compile(
    r'\bv\.\s.{2,120}?\b\d{1,4}\s+(?:U\.\s?S\.|S\.\s?Ct\.|F\.\s?(?:2d|3d|4th|Supp\.?(?:\s?\d?d)?)|[A-Z]\.[A-Z]\.(?:\s?\dd)?|'
    r'[A-Z][a-z]{1,6}\.\s?(?:App\.\s?)?(?:\dd|\d(?:st|nd|rd|th))?|WL|EWCA|UKSC|AC|QB|WLR)\s+\d+|'
    r'\(\s*\d{1,2}(?:st|nd|rd|th)\s+Cir\.\s+(?:19|20)\d{2}\s*\)'
)
# Statistical and analysis software cited as such.
_SOFTWARE_CITATION_RE = re.compile(
    r"(\bR\s+Core\s+Team\b|\bR\s+Foundation\s+for\s+Statistical\s+Computing\b|\bSAS\s+Institute\b|\bStataCorp\b|"
    r"\bStata\s+Statistical\s+Software\b|\bIBM\s+SPSS\s+Statistics\b|\bIBM\s+Corp\b|\bSPSS\s+Inc\b|\bGraphPad\s+Software\b|"
    r"\bMathWorks\b|\bstatistical\s+software\b|\buser'?s\s+guide\b)",
    re.IGNORECASE,
)
# Vancouver book imprint: "Place: Publisher; 2014" (or ", 2014").
_IMPRINT_RE = re.compile(r"\b[A-Z][A-Za-z.]+(?:\s[A-Z][A-Za-z.]+)?(?:,\s*[A-Z]{2})?\s*:\s*[A-Z][^;:.]{1,60}[;,]\s*(?:19|20)\d{2}\b")
_CHAPTER_RE = re.compile(r'\bchapter\s+\d+\b', re.IGNORECASE)
_S_PAGE_RE = re.compile(r'(?:^|[\s:;,(p.])S\d{1,4}(?:\s*[-\u2013]\s*S?\d{1,4})?\b')
_GUIDELINE_RE = re.compile(
    r'(\bpractice\s+(?:guidelines?|parameters?|standards?|advisory)\b|\bclinical\s+(?:practice\s+)?guidelines?\b|'
    r'\bguidelines?\s+(?:for|on)\b|\bguidance\s+(?:for|on)\b|\bposition\s+(?:statement|paper)\b|\bscientific\s+statement\b|'
    r'\bconsensus\s+(?:statement|document|guidelines?|conference|report|recommendations?|criteria)\b|'
    r'\b(?:quality\s+improvement|reporting|training|credentialing|performance|competency)\s+standards?\b|'
    r'\bstandards?\s+(?:of|for)\s+(?:practice|care|training|reporting|performance)\b|\bappropriateness\s+criteria\b|'
    r'\brecommendations?\s+(?:of|from)\s+the\b|\bexpert\s+(?:panel|consensus)\b)',
    re.IGNORECASE,
)
_SOCIETY_RE = re.compile(
    r'(?i:\b(society|societies|association|college|academy|council|federation|committee|task\s+force|working\s+group|'
    r'collaborat\w+|consortium)\b)|\b[A-Z]{2,6}(?:/[A-Z]{2,6})+\b',
)
_CONSENSUS_RE = re.compile(r'\bconsensus\b', re.IGNORECASE)
_BOOK_CHAPTER_RE = re.compile(r'(?:^|[.\s])In:\s|\bIn\s+[^.]{2,80}\(eds?\.?\)|\(eds?\.?\)|\beds?\.\s*[,:;]|\bedited\s+by\b', re.IGNORECASE)
_EDITION_RE = re.compile(r'\b\d+(?:st|nd|rd|th)\s+ed(?:n|ition)?\b\.?|\b(?:revised|new)\s+edition\b', re.IGNORECASE)
_PUBLISHER_CITY_RE = re.compile(
    r"\b[A-Z][A-Za-z.]+(?:\s[A-Z][A-Za-z.]+)?(?:,\s*[A-Z]{2})?\s*:\s*[A-Z][\w&.' ]{1,60}?"
    r"(?:Press|Publishers?|Publishing|Verlag|Company|Co\.|Inc\.?|Ltd\.?|Books|Saunders|Mosby|Elsevier|Springer|Wiley|"
    r"Thieme|Lippincott|Williams|Wilkins|Raven|Churchill|Livingstone|Karger|Blackwell|McGraw[- ]Hill|Butterworths?|Arnold)\b"
)
_ACCESSED_RE = re.compile(
    r'\b(?:accessed|retrieved|last\s+(?:visited|accessed)|cited|consulted)\b[^.;]{0,40}\b(?:19|20)\d{2}\b|\[\s*internet\s*\]|'
    r'\bavailable\s+(?:at|from|online)\s*:',
    re.IGNORECASE,
)
_JOURNAL_CITATION_RE = re.compile(r'\b(?:19|20)\d{2}\s*;\s*\d+\s*(?:\([^)]*\))?\s*:\s*[eS]?\d+')
_VENUE_HINT_RE = re.compile(r'\b(journal|proceedings|proc\.|conference|transactions|trans\.|letters|review|symposium|workshop|annals|arxiv|preprint|bulletin|advances\s+in)\b', re.IGNORECASE)

_BIBTEX_TYPE_MAP = {
    'article': 'paper', 'inproceedings': 'paper', 'conference': 'paper', 'incollection': 'paper',
    'book': 'book', 'inbook': 'book', 'booklet': 'book', 'proceedings': 'book', 'collection': 'book',
    'phdthesis': 'thesis', 'mastersthesis': 'thesis', 'thesis': 'thesis',
    'techreport': 'report', 'report': 'report', 'manual': 'report',
    'dataset': 'dataset', 'software': 'software', 'online': 'web', 'electronic': 'web', 'www': 'web',
    'standard': 'standard', 'patent': 'other',
}
_JATS_TYPE_MAP = {
    'journal': 'paper', 'confproc': 'paper', 'preprint': 'paper', 'book': 'book', 'thesis': 'thesis',
    'report': 'report', 'gov': 'report', 'web': 'web', 'webpage': 'web', 'website': 'web',
    'data': 'dataset', 'database': 'dataset', 'software': 'software', 'computer-program': 'software',
    'standard': 'standard', 'patent': 'other', 'legal': 'other', 'newspaper': 'web',
}


# Explicit source types that grey-literature cues never override.
_DEFINITE_SOURCE_TYPES = frozenset({
    'book', 'inbook', 'booklet', 'collection', 'phdthesis', 'mastersthesis', 'thesis', 'dataset', 'software',
    'techreport', 'report', 'manual', 'standard', 'patent',
    'data', 'database', 'computer-program', 'legal',
})


def _grey_literature_type(reference: Dict[str, Any]) -> Optional[str]:
    """Type for meeting abstracts, guidelines, IFUs, regulatory documents,
    trial registrations, monographs/chapters and web pages, or None.

    These are the reference kinds that bibliographic indexes mostly do not
    hold, so analysts need to separate them from journal articles.
    """
    title = str(reference.get('title') or '')
    venue = str(reference.get('venue') or reference.get('journal') or '')
    raw = str(reference.get('raw_text') or '')
    url = str(reference.get('url') or reference.get('cited_url') or '')
    doi = str(reference.get('doi') or '')
    pages = str(reference.get('pages') or reference.get('page') or '')
    publisher = str(reference.get('publisher') or '')
    blob = ' '.join(part for part in (title, venue, raw, publisher) if part)
    journal_like = bool(_VENUE_HINT_RE.search(venue)) or bool(_JOURNAL_CITATION_RE.search(raw))

    # Trial registrations: a registry record, not an article about the trial.
    registry_text = _TRIAL_REGISTRATION_RE.search(blob) or _TRIAL_REGISTRY_HOST_RE.search(venue + ' ' + raw)
    if _TRIAL_REGISTRY_HOST_RE.search(url) or (registry_text and not doi and not journal_like):
        return 'trial_registration'
    # Regulatory documents (clearances, adverse-event databases, notices).
    if _REGULATORY_HOST_RE.search(url) and not doi:
        return 'regulatory'
    if _REGULATORY_STRONG_RE.search(blob) and not doi and not journal_like:
        return 'regulatory'
    if (_REGULATORY_AGENCY_RE.search(venue) or _REGULATORY_AGENCY_RE.search(publisher)) and not doi:
        return 'regulatory'
    if _REGULATORY_AGENCY_RE.search(' '.join((title, raw))) and not doi and not journal_like and not venue:
        return 'regulatory'
    # Manufacturer instructions for use, package inserts, manuals.
    if _IFU_RE.search(blob) and not doi:
        return 'instructions_for_use'
    # Court opinions and other legal citations.
    no_journal = not doi and not journal_like and not _VENUE_HINT_RE.search(venue)
    if _LEGAL_CASE_RE.search(raw or title) and no_journal:
        return 'other'
    # Statistical and analysis software.
    if _SOFTWARE_CITATION_RE.search(blob) and no_journal:
        return 'software'
    # Meeting abstracts: an explicit marker, a meeting as the venue, the RSNA
    # programme issue, or a supplement issue with S-, A- or abstract-numbered pages.
    if _ABSTRACT_MARKER_RE.search(blob) or _TRAILING_ABSTRACT_RE.search(raw):
        return 'meeting_abstract'
    if not doi and not journal_like and 'proceedings' not in blob.lower() and _MEETING_VENUE_RE.search(' '.join((venue, raw))):
        return 'meeting_abstract'
    if _PROGRAM_ISSUE_RE.search(raw):
        return 'meeting_abstract'
    if _ISSUE_SUPPLEMENT_RE.search(raw) and (_ABSTRACT_PAGE_RE.search(raw) or re.search(r'\d{1,5}A\b|\bA\d{1,5}\b', pages)):
        return 'meeting_abstract'
    supplement = _SUPPLEMENT_RE.search(' '.join((venue, raw, str(reference.get('issue') or ''), str(reference.get('volume') or ''))))
    if supplement and (_S_PAGE_RE.search(' ' + pages) or _S_PAGE_RE.search(raw)):
        return 'meeting_abstract'
    # Practice guidelines, standards and position or consensus statements.
    if _GUIDELINE_RE.search(' '.join((title, raw))):
        return 'guideline'
    if _CONSENSUS_RE.search(title) and _SOCIETY_RE.search(' '.join((title, venue, raw))):
        return 'guideline'
    # Reports and guidance documents of official public-health bodies.
    if no_journal and 'arxiv' not in blob.lower():
        authors_text = ' '.join(str(a) for a in (reference.get('authors') or []) if a)
        if _PUBLIC_BODY_HOST_RE.search(url) or _GUIDANCE_SERIES_RE.search(blob) or \
                _PUBLIC_BODY_RE.search(' '.join((authors_text, raw, publisher))) or \
                _PUBLIC_BODY_ACRONYM_RE.search(authors_text) or _PUBLIC_BODY_ACRONYM_RE.search(publisher) or \
                _PUBLIC_BODY_ACRONYM_RE.search(raw):
            return 'report'
    # Books and chapters: "In: ... (eds)", editions, "City: Publisher".
    if not journal_like:
        if _BOOK_CHAPTER_RE.search(raw) or _EDITION_RE.search(blob) or _CHAPTER_RE.search(raw):
            return 'book'
        if _PUBLISHER_CITY_RE.search(raw) or _PUBLISHER_CITY_RE.search(venue):
            return 'book'
        if _BOOK_PUBLISHER_RE_MEDICAL.search(' '.join((venue, raw, publisher))):
            return 'book'
        if _IMPRINT_RE.search(raw) and not _VENUE_HINT_RE.search(venue):
            return 'book'
    # Web pages: a URL with an access date and nothing that names a journal.
    if url and not doi and not journal_like and _ACCESSED_RE.search(raw):
        return 'web'
    if not url and not doi and not journal_like and re.search(r'\[\s*internet\s*\]|https?://', raw, re.IGNORECASE) \
            and _ACCESSED_RE.search(raw):
        return 'web'
    return None


def classify_reference_type(reference: Dict[str, Any]) -> str:
    """Coarse reference type from documented heuristics.

    Order: grey-literature cues (trial registrations, regulatory documents,
    instructions for use, meeting abstracts, guidelines and consensus
    statements, books and chapters, web pages with an access date) unless the
    source gave a definite type → explicit source type (BibTeX entry type,
    JATS publication-type) → standards → theses → dataset/software
    identifiers and hosts → reports → arXiv/DOI/venue evidence of a paper →
    publisher-only evidence of a book → bare URL → ``other``. The result
    feeds the "academic-paper-like" denominator (``paper`` and ``thesis``);
    it is descriptive only, never changes a verification verdict, and should
    be spot-checked in the manual validation sample.
    """
    bibtex_type = (reference.get('bibtex_type') or '').strip().lower()
    jats_type = (reference.get('jats_publication_type') or '').strip().lower()
    if bibtex_type not in _DEFINITE_SOURCE_TYPES and jats_type not in _DEFINITE_SOURCE_TYPES:
        grey = _grey_literature_type(reference)
        if grey:
            return grey
    if bibtex_type in _BIBTEX_TYPE_MAP:  # @misc is deliberately absent: it says nothing
        return _BIBTEX_TYPE_MAP[bibtex_type]
    if jats_type in _JATS_TYPE_MAP and jats_type not in ('other',):
        return _JATS_TYPE_MAP[jats_type]

    title = reference.get('title') or ''
    venue = reference.get('venue') or reference.get('journal') or ''
    raw = reference.get('raw_text') or ''
    url = (reference.get('url') or reference.get('cited_url') or '').lower()
    doi = (reference.get('doi') or '').lower()
    blob = ' '.join((title, venue, raw))

    if _STANDARD_RE.search(blob):
        return 'standard'
    if _THESIS_RE.search(blob):
        return 'thesis'
    if doi.startswith(_DATASET_DOI_PREFIXES) or any(host in url for host in _DATASET_HOSTS):
        if any(host in url for host in ('github.com',)):
            return 'software'
        return 'dataset'
    if any(host in url for host in _SOFTWARE_HOSTS):
        return 'software'
    if _REPORT_RE.search(blob):
        return 'report'
    if reference.get('type') == 'arxiv' or 'arxiv.org' in url or re.search(r'arxiv', venue, re.IGNORECASE):
        return 'paper'
    if venue and _VENUE_HINT_RE.search(venue):
        return 'paper'
    if doi:
        return 'paper'
    if venue and _BOOK_PUBLISHER_RE.search(venue) and not _VENUE_HINT_RE.search(venue):
        return 'book'
    if title and venue:
        return 'paper'
    if _BOOK_PUBLISHER_RE.search(raw) and not _VENUE_HINT_RE.search(raw):
        return 'book'
    authors = reference.get('authors') or []
    if url and (not title or 'URL Reference' in authors):
        return 'web'
    if url and not venue and not doi:
        return 'web'
    if title and authors:
        return 'paper'
    return 'other'


def _codes(errors: Optional[Sequence[Dict[str, Any]]]) -> Tuple[List[str], List[str], List[str]]:
    error_codes: List[str] = []
    warning_codes: List[str] = []
    info_codes: List[str] = []
    for error in errors or []:
        if error.get('error_type'):
            error_codes.append(str(error['error_type']))
        elif error.get('warning_type'):
            warning_codes.append(str(error['warning_type']))
        elif error.get('info_type'):
            info_codes.append(str(error['info_type']))
    return (list(dict.fromkeys(error_codes)), list(dict.fromkeys(warning_codes)), list(dict.fromkeys(info_codes)))


def classify_outcome(
    errors: Optional[Sequence[Dict[str, Any]]],
    verified_data: Optional[Dict[str, Any]],
    reference_url: Optional[str],
    source_trace: Optional[Dict[str, Any]],
    min_negative_sources: int = 0,
    count_sources: Sequence[str] = (),
) -> str:
    """Three-state outcome (plus ``not_checked``) for one reference.

    *min_negative_sources* relaxes the strict rule: when > 0, a reference with
    failed lookups is still ``not_found`` if at least that many sources
    answered negatively. The default (0) is strict: any failed lookup makes
    an unmatched reference ``indeterminate``. *count_sources*, when given,
    limits the negatives that count toward *min_negative_sources* to those
    sources (``--not-found-sources``). Sources that were not applicable or
    skipped never count, either way.
    """
    from refchecker.core.not_found_kind import KIND_NOT_PUBLIC, KIND_UNPARSED, unverified_kind
    kind, _sentence = unverified_kind(errors)
    if kind == KIND_NOT_PUBLIC:
        return OUTCOME_NOT_PUBLIC
    if kind == KIND_UNPARSED:
        return OUTCOME_NOT_CHECKED
    error_codes, _warnings, _info = _codes(errors)
    unverified = 'unverified' in error_codes or any(
        (error.get('warning_type') == 'unverified' or error.get('info_type') == 'unverified')
        for error in errors or []
    )
    if isinstance(verified_data, dict) and verified_data and not unverified:
        return OUTCOME_VERIFIED
    if any(code in ('processing_failed', 'api_failure') for code in error_codes):
        return OUTCOME_INDETERMINATE
    if not unverified:
        if not errors:
            # Nothing matched and nothing complained: the checker skipped it
            # (bare URL) or accepted the cited URL without a database record.
            trace = source_trace or {}
            if reference_url and trace.get('queried'):
                return OUTCOME_VERIFIED
            return OUTCOME_NOT_CHECKED
        # Errors without a match and without an explicit "unverified": a URL
        # or identifier problem on a reference no source confirmed.
    trace = source_trace or {}
    answers = answers_from_trace(trace)
    if answers:
        counts = count_states(answers)
        n_failed = counts[STATE_FAILED]
        n_negative = counts[STATE_NEGATIVE]
        if not n_failed and not n_negative:
            # Nothing could be asked (every source was not applicable or skipped).
            return OUTCOME_INDETERMINATE
        if not n_failed:
            return OUTCOME_NOT_FOUND
        counted = len(counted_negative_sources(answers, count_sources))
        if min_negative_sources and counted >= min_negative_sources:
            return OUTCOME_NOT_FOUND
        return OUTCOME_INDETERMINATE
    queried = trace.get('queried') or []
    failed = trace.get('failed') or []
    negative = max(0, len(queried) - len({item.get('name') for item in failed}))
    if not queried and not failed:
        counted = [error for error in errors or [] if 'sources_checked' in error]
        if counted:
            checked = int(counted[0].get('sources_checked') or 0)
            negative = int(counted[0].get('sources_negative') or 0)
            if checked == 0:
                return OUTCOME_INDETERMINATE
            if negative >= checked:
                return OUTCOME_NOT_FOUND
            if min_negative_sources and negative >= min_negative_sources:
                return OUTCOME_NOT_FOUND
            return OUTCOME_INDETERMINATE
        return OUTCOME_INDETERMINATE
    if not failed:
        return OUTCOME_NOT_FOUND
    if min_negative_sources and negative >= min_negative_sources:
        return OUTCOME_NOT_FOUND
    return OUTCOME_INDETERMINATE


def _author_names(authors: Any) -> List[str]:
    names: List[str] = []
    for author in authors or []:
        if isinstance(author, dict):
            name = author.get('name') or author.get('display_name') or ''
        else:
            name = str(author)
        name = name.strip()
        if name:
            names.append(name)
    return names


def _surname(name: str) -> str:
    name = re.sub(r'\s+', ' ', name or '').strip()
    if not name:
        return ''
    if ',' in name:
        return name.split(',', 1)[0].strip().lower()
    words = name.split(' ')
    while len(words) > 1 and re.fullmatch(r'(?:[A-Z]\.?-?){1,3}', words[-1]):
        words.pop()  # "Doe JA" keeps the surname first
    return words[-1].strip().lower()


def _matched_fields(verified_data: Optional[Dict[str, Any]], reference_url: Optional[str]) -> Dict[str, Any]:
    data = verified_data if isinstance(verified_data, dict) else {}
    external = data.get('externalIds') or {}
    matched_id = ''
    if external.get('DOI'):
        matched_id = f"doi:{external['DOI']}"
    elif external.get('ArXiv') or data.get('arxivId'):
        matched_id = f"arxiv:{external.get('ArXiv') or data.get('arxivId')}"
    elif data.get('paperId'):
        matched_id = f"s2:{data['paperId']}"
    elif data.get('pmid') or external.get('PubMed'):
        matched_id = f"pmid:{data.get('pmid') or external.get('PubMed')}"
    elif data.get('doi') or data.get('DOI'):
        matched_id = f"doi:{data.get('doi') or data.get('DOI')}"
    elif data.get('id'):
        matched_id = str(data['id'])
    if not matched_id and data:
        doi_in_url = re.search(r'doi\.org/(10\.\S+)$', reference_url or data.get('url') or '', re.IGNORECASE)
        if doi_in_url:
            matched_id = f'doi:{doi_in_url.group(1)}'
    venue = data.get('venue') or ''
    if isinstance(venue, dict):
        venue = venue.get('name') or venue.get('display_name') or ''
    if not venue and isinstance(data.get('journal'), dict):
        venue = data['journal'].get('name') or ''
    verified_by = data.get('_verified_by') or []
    if not isinstance(verified_by, (list, tuple)):
        verified_by = [verified_by]
    matched_url = reference_url or data.get('url') or ''
    matched_source = data.get('_matched_database') or data.get('_matched_checker') or ''
    if not matched_source and data:
        # Results resolved outside the per-source cascade (batch prefetch,
        # caches) carry no source stamp; the record URL still identifies it.
        lowered = matched_url.lower()
        for host, name in (('semanticscholar.org', 'Semantic Scholar'), ('arxiv.org', 'ArXiv'),
                           ('openalex.org', 'OpenAlex'), ('dblp.org', 'DBLP'), ('openreview.net', 'OpenReview'),
                           ('aclanthology.org', 'ACL Anthology'), ('pubmed.ncbi.nlm.nih.gov', 'PubMed'),
                           ('doi.org', 'DOI')):
            if host in lowered:
                matched_source = name
                break
    return {
        'matched_source': matched_source,
        'matched_id': matched_id,
        'matched_url': matched_url,
        'matched_by': str(data.get('_match_basis') or ''),
        'matched_title': data.get('title') or '',
        'matched_authors': _author_names(data.get('authors')),
        'matched_year': data.get('year'),
        'matched_venue': venue or '',
        'verified_by': [str(item) for item in verified_by if item],
    }


def _similarities(reference: Dict[str, Any], matched: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {'title_similarity': None, 'author_match': None, 'first_author_match': None, 'year_delta': None}
    if not matched.get('matched_title') and not matched.get('matched_authors'):
        return result
    # A title read from the DOI record is scored as the citation has it.
    cited_title = reference.get('title_citation_text') or reference.get('title') or ''
    if cited_title and matched.get('matched_title'):
        try:
            from refchecker.utils.text_utils import calculate_title_similarity
            result['title_similarity'] = round(float(calculate_title_similarity(cited_title, matched['matched_title'])), 4)
        except Exception as exc:  # scoring must never break the export
            logger.debug('title similarity failed: %s', exc)
    cited_authors = [name for name in _author_names(reference.get('authors')) if name != 'URL Reference']
    if cited_authors and matched.get('matched_authors'):
        try:
            from refchecker.utils.text_utils import compare_authors
            ok, _message = compare_authors(cited_authors, matched['matched_authors'])
            result['author_match'] = bool(ok)
        except Exception as exc:
            logger.debug('author comparison failed: %s', exc)
        first_cited = _surname(cited_authors[0])
        first_matched = _surname(matched['matched_authors'][0])
        if first_cited and first_matched:
            result['first_author_match'] = first_cited == first_matched
    try:
        cited_year = int(reference.get('year')) if reference.get('year') else None
        matched_year = int(matched.get('matched_year')) if matched.get('matched_year') else None
        if cited_year and matched_year:
            result['year_delta'] = cited_year - matched_year
    except (TypeError, ValueError):
        pass
    return result


def _arxiv_id(reference: Dict[str, Any]) -> str:
    for value in (reference.get('url') or '', reference.get('venue') or '', reference.get('raw_text') or ''):
        match = re.search(r'arxiv(?:\.org/(?:abs|pdf)/|[:\s]+)(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})', value, re.IGNORECASE)
        if match:
            return match.group(1)
    return ''


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


#: ``locator_check`` before the occupied-locator check has run for a row
#: (rows the check does not apply to keep it).
LOCATOR_NOT_CHECKED = 'not_checked'
#: Outcomes the occupied-locator check runs for: every source answered and
#: none had the work. (Indeterminate rows are settled by --retry-indeterminate
#: first; the retry pass runs the check on rows that end not_found.)
LOCATOR_OUTCOMES = UNMATCHED_OUTCOMES


def _pre_indexing_era(year: Any) -> Optional[bool]:
    try:
        return int(str(year)[:4]) < PRE_INDEXING_YEAR
    except (TypeError, ValueError):
        return None


def doi_source(reference: Dict[str, Any], matched_id: str = '') -> str:
    """Where the reference's DOI came from.

    ``cited`` (written in the citation), ``publisher`` or ``crossref`` (a
    Crossref deposit; ``crossref`` means Crossref's own matching asserted
    it, not the citing publisher), ``supplied`` (given next to the citation in
    a list the user supplied), ``matched`` (no DOI was cited; RefChecker
    found the work and it has one), or empty. A DOI asserted by matching
    implies the work exists, so audits restricted to references with
    identifiers must not count ``crossref`` DOIs as independent evidence.
    """
    if reference.get('doi'):
        asserted = str(reference.get('crossref_doi_asserted_by') or '').strip().lower()
        if asserted in ('publisher', 'crossref'):
            return asserted
        return str(reference.get('doi_source') or 'cited')
    if str(matched_id).startswith('doi:'):
        return 'matched'
    return ''


#: Near-miss diagnostics: the closest record any source returned for an
#: unmatched reference, and which of its fields agree with the citation.
NEAR_MISS_COLUMNS = ['near_miss_source', 'near_miss_title', 'near_miss_id', 'near_miss_title_similarity',
                     'near_miss_agree', 'near_miss_conflict']
NEAR_MISS_AGREE_TITLE = 0.9
NEAR_MISS_CONFLICT_TITLE = 0.5


def _field_agreement(reference: Dict[str, Any], candidate: Dict[str, Any], title_similarity: Optional[float]
                     ) -> Tuple[List[str], List[str]]:
    agree: List[str] = []
    conflict: List[str] = []
    if title_similarity is not None:
        if title_similarity >= NEAR_MISS_AGREE_TITLE:
            agree.append('title')
        elif title_similarity < NEAR_MISS_CONFLICT_TITLE:
            conflict.append('title')
    cited_authors = [name for name in _author_names(reference.get('authors')) if name not in ('et al.', 'URL Reference')]
    if cited_authors and candidate.get('authors'):
        same = _surname(cited_authors[0]) == _surname(candidate['authors'][0])
        (agree if same else conflict).append('first_author')
    try:
        cited_year = int(str(reference.get('year'))[:4]) if reference.get('year') else None
    except ValueError:
        cited_year = None
    if cited_year and candidate.get('year'):
        (agree if abs(cited_year - int(candidate['year'])) <= 1 else conflict).append('year')
    cited_venue = str(reference.get('venue') or reference.get('journal') or '')
    if cited_venue and candidate.get('venue'):
        try:
            from refchecker.utils.text_utils import are_venues_substantially_different
            different = bool(are_venues_substantially_different(cited_venue, candidate['venue']))
        except Exception:
            different = None
        if different is not None:
            (conflict if different else agree).append('venue')
    from refchecker.core.locator_check import cited_locator, page_in_range
    _venue, volume, first_page = cited_locator(reference)
    if volume and candidate.get('volume'):
        (agree if str(candidate['volume']).strip() == volume else conflict).append('volume')
    if first_page and candidate.get('pages'):
        (agree if page_in_range(first_page, candidate['pages']) else conflict).append('pages')
    return agree, conflict


def near_miss(reference: Dict[str, Any], queries: Optional[Sequence[Dict[str, Any]]]) -> Dict[str, Any]:
    """The ``near_miss_*`` columns: the returned record closest to the citation.

    Chosen by title similarity, then by the number of agreeing fields. It
    separates a garbled citation of a real work (title and most fields
    agree), a citation that mixes details of several works (some fields
    agree, others conflict) and one with nothing similar (no candidate, or
    every field conflicts). Descriptive only.
    """
    result: Dict[str, Any] = {column: '' for column in NEAR_MISS_COLUMNS}
    result['near_miss_title_similarity'] = None
    cited_title = str(reference.get('title') or '')
    best = None
    for entry in queries or []:
        for candidate in entry.get('candidates') or []:
            similarity = None
            if cited_title and candidate.get('title'):
                try:
                    from refchecker.utils.text_utils import calculate_title_similarity
                    similarity = round(float(calculate_title_similarity(cited_title, candidate['title'])), 4)
                except Exception:
                    similarity = None
            agree, conflict = _field_agreement(reference, candidate, similarity)
            key = (similarity or 0.0, len(agree) - len(conflict))
            if best is None or key > best[0]:
                best = (key, entry.get('source') or '', candidate, similarity, agree, conflict)
    if best is None:
        return result
    _key, source, candidate, similarity, agree, conflict = best
    result.update({
        'near_miss_source': source,
        'near_miss_title': candidate.get('title') or '',
        'near_miss_id': candidate.get('id') or '',
        'near_miss_title_similarity': similarity,
        'near_miss_agree': ','.join(agree),
        'near_miss_conflict': ','.join(conflict),
    })
    return result


def apply_locator_check(row: Dict[str, Any], reference: Dict[str, Any], checker: Any) -> None:
    """Fill the ``locator_*`` columns for an unmatched reference (descriptive only)."""
    if checker is None or row.get('outcome') not in LOCATOR_OUTCOMES:
        return
    try:
        row.update(checker.check(reference))
    except Exception as exc:  # the check must never break the export
        logger.debug('locator check failed: %s', exc)
        row['locator_check'] = 'failed'
    if row.get('outcome') == OUTCOME_NOT_INDEXED and row.get('locator_check') == 'occupied' \
            and row.get('locator_same_first_author') is not True:
        # Another article stands at the cited place: "often not indexed" does
        # not explain that. One by the cited first author can be the cited
        # work under another translation of its title.
        row.update({'outcome': OUTCOME_NOT_FOUND, 'verdict': OUTCOME_NOT_FOUND,
                    'outcome_reason': '', 'outcome_reason_text': ''})
        apply_flag(row)


def _describe_outcome(outcome: str, reference: Dict[str, Any], errors: Optional[Sequence[Dict[str, Any]]]
                      ) -> Tuple[str, str, str]:
    """``(outcome, outcome_reason, outcome_reason_text)`` with the kind of "not found"."""
    from refchecker.core.not_found_kind import LOCATOR_OCCUPIED_KEY, indexing_cues, not_public_marker
    cues: List[Sequence[str]] = []
    if outcome == OUTCOME_NOT_PUBLIC:
        cues = next((error['unverified_cues'] for error in errors or [] if error.get('unverified_cues')), [])
    elif outcome == OUTCOME_NOT_FOUND and not any(
            error.get('error_type') in ('doi', 'arxiv_id', 'url') for error in errors or []):
        cues = [] if any(error.get(LOCATOR_OCCUPIED_KEY) for error in errors or []) else indexing_cues(reference)
        if cues:
            outcome = OUTCOME_NOT_INDEXED
        else:
            # "(unpublished data)" on a journal citation: searched for, not
            # found, and still flagged. The words are recorded.
            marker = not_public_marker(reference)
            cues = [marker] if marker else []
    return outcome, '; '.join(cue[0] for cue in cues), '; '.join(cue[1] for cue in cues)


def build_reference_row(
    paper_context: Dict[str, Any],
    ref_index: int,
    reference: Dict[str, Any],
    errors: Optional[Sequence[Dict[str, Any]]],
    reference_url: Optional[str],
    verified_data: Optional[Dict[str, Any]],
    source_trace: Optional[Dict[str, Any]] = None,
    min_negative_sources: int = 0,
    from_cache: bool = False,
    count_sources: Sequence[str] = (),
    find_place: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Build the export row for one reference (before hallucination review).

    *find_place* looks up the cited place when the trace has no finding for it.
    """
    trace = source_trace or {}
    # The place findings have columns of their own.
    errors = [error for error in errors or [] if error.get('info_type') not in PLACE_NOTE_CODES]
    error_codes, warning_codes, info_codes = _codes(errors)
    outcome = classify_outcome(errors, verified_data, reference_url, trace, min_negative_sources, count_sources)
    identifiable = bool(
        (reference.get('title') or '').strip() or reference.get('doi') or _arxiv_id(reference)
        or reference.get('pmid') or reference.get('url') or reference.get('cited_url')
    )
    from refchecker.core.not_found_kind import KIND_UNPARSED, unverified_kind
    if outcome != OUTCOME_VERIFIED and (not identifiable or unverified_kind(errors)[0] == KIND_UNPARSED):
        # Nothing to search for: the citation string was never parsed into a
        # title or identifier. A lookup of an empty reference proves nothing.
        outcome = OUTCOME_NOT_CHECKED
        info_codes = list(dict.fromkeys(info_codes + ['unparsed_reference']))
        error_codes = [code for code in error_codes if code != 'unverified']
    outcome, outcome_reason, outcome_reason_text = _describe_outcome(outcome, reference, errors)
    merge = next((error for error in errors or [] if error.get('warning_type') == 'possible_deposit_merge'), {})
    matched = _matched_fields(verified_data if outcome == OUTCOME_VERIFIED else None,
                              reference_url if outcome == OUTCOME_VERIFIED else None)
    reference_type = classify_reference_type(reference)
    from refchecker.core.locator_check import cited_locator
    locator = cited_locator(reference)
    real_errors = [code for code in error_codes if code != 'unverified']
    if outcome == OUTCOME_VERIFIED:
        verdict = 'verified_with_errors' if real_errors else ('verified_with_warnings' if warning_codes else 'verified')
    else:
        verdict = outcome
    answers = answers_from_trace(trace)
    if trace.get('answers'):
        queried = called_sources(answers)
        failed = failed_sources(answers)
        negative = len(negative_sources(answers))
        negative_counted = len(counted_negative_sources(answers, count_sources))
    else:
        # A trace written before per-source states existed.
        queried = list(trace.get('queried') or [])
        failed = [
            {'name': item.get('name', ''), 'reason': item.get('failure_type', '')}
            for item in (trace.get('failed') or [])
        ]
        negative = max(0, len(queried) - len({item['name'] for item in failed}))
        if not queried and not failed:
            counted = [error for error in errors or [] if 'sources_checked' in error]
            if counted:
                negative = int(counted[0].get('sources_negative') or 0)
        elif outcome == OUTCOME_VERIFIED:
            negative = max(0, negative - 1)  # one of the answering sources is the match
        negative_counted = len([name for name in negative_sources(answers, count_sources)]) if count_sources else negative
    details = []
    for error in errors or []:
        detail = error.get('error_details') or error.get('warning_details') or error.get('info_details') or ''
        if detail:
            details.append(str(detail))

    row: Dict[str, Any] = {
        'schema_version': SCHEMA_VERSION,
        'paper_id': paper_context.get('paper_id', ''),
        'input_spec': paper_context.get('input_spec', ''),
        'paper_title': paper_context.get('paper_title', ''),
        'paper_year': paper_context.get('paper_year'),
        'paper_venue': paper_context.get('paper_venue', ''),
        'paper_url': paper_context.get('paper_url', ''),
        'extraction_method': paper_context.get('extraction_method', ''),
        'list_source': paper_context.get('list_source') or '',
        'list_retrieved': paper_context.get('list_retrieved') or '',
        # 'low' = fields came from the deterministic plain-text heuristics.
        'extraction_confidence': str(reference.get('extraction_confidence') or 'normal'),
        'ref_index': ref_index,
        'repeats_ref_index': reference.get('repeats_reference') or '',
        'raw_text': reference.get('raw_text') or '',
        'ref_title': reference.get('title') or '',
        'ref_authors': [name for name in _author_names(reference.get('authors'))],
        'ref_year': reference.get('year'),
        'ref_venue': reference.get('venue') or reference.get('journal') or '',
        'ref_doi': reference.get('doi') or '',
        'ref_arxiv_id': _arxiv_id(reference),
        'ref_url': reference.get('url') or reference.get('cited_url') or '',
        'ref_volume': locator[1],
        'ref_issue': str(reference.get('cited_issue') or reference.get('issue') or reference.get('number') or '').strip(),
        'ref_first_page': locator[2],
        'reference_type': reference_type,
        'academic_like': reference_type in ACADEMIC_TYPES,
        'pre_indexing_era': _pre_indexing_era(reference.get('year')),
        'outcome': outcome,
        'outcome_reason': outcome_reason,
        'outcome_reason_text': outcome_reason_text,
        'verdict': verdict,
        'error_codes': error_codes,
        # Errors that are only spelling variants (still counted as errors).
        'minor_error_codes': list(dict.fromkeys(
            str(error['error_type']) for error in errors or []
            if error.get('error_type') and error.get('minor')
        )),
        'warning_codes': warning_codes,
        'info_codes': info_codes,
        'error_details': details,
        'sources_queried': queried,
        'sources_failed': failed,
        'n_sources_negative': negative,
        'n_sources_negative_counted': negative_counted,
        'source_answers': format_source_answers(answers),
        'source_queries': format_queries(trace.get('queries')),
        'near_miss_source': '',
        'near_miss_title': '',
        'near_miss_id': '',
        'near_miss_title_similarity': None,
        'near_miss_agree': '',
        'near_miss_conflict': '',
        'hallucination_verdict': '',
        'hallucination_explanation': '',
        'deciding_stage': STAGE_DETERMINISTIC,
        'evidence_url': matched['matched_url'],
        'title_as_parsed': reference.get('title_as_parsed') or '',
        'title_repaired_from_doi': bool(reference.get('title_repaired_from_doi')),
        'title_repair_doi': reference.get('title_repair_doi') or '',
        'title_repair_match': reference.get('title_repair_match') or '',
        'title_repair_similarity': reference.get('title_repair_similarity'),
        'merge_title': merge.get('title_match_title') or '',
        'merge_doi': merge.get('title_match_doi') or '',
        'merge_source': merge.get('title_match_source') or '',
        'locator_check': LOCATOR_NOT_CHECKED,
        'locator_occupied_by_title': '',
        'locator_occupied_by_doi': '',
        'locator_title_similarity': None,
        'locator_same_first_author': None,
        'locator_source': '',
        'locator_query': '',
        'flagged': False,
        'flag_basis': '',
        'from_cache': bool(from_cache),
        'checked_at': utc_now(),
        **place_columns_for(reference, trace, verified_data, errors, find_place),
        # JSONL only (not a CSV column): the reference as it was verified, so
        # --retry-indeterminate can re-verify it exactly.
        'reference_input': reference_input(reference),
    }
    row.update(matched)
    row['ref_doi_source'] = doi_source(reference, matched.get('matched_id') or '')
    if outcome in UNMATCHED_OUTCOMES or outcome == OUTCOME_INDETERMINATE:
        try:
            row.update(near_miss(reference, trace.get('queries')))
        except Exception as exc:  # diagnostics must never break the export
            logger.debug('near-miss diagnostics failed: %s', exc)
    row.update(_similarities(reference, matched))
    for key, value in (paper_context.get('strata') or {}).items():
        row[f'stratum_{key}'] = value
    apply_flag(row)
    return row


# Reference fields kept in ``reference_input`` (what the checkers read).
_REFERENCE_INPUT_KEYS = (
    'title', 'authors', 'year', 'venue', 'journal', 'booktitle', 'publisher', 'volume', 'issue', 'pages',
    'doi', 'url', 'cited_url', 'arxiv_id', 'pmid', 'pmcid', 'openalex_id', 'isbn', 'type', 'raw_text',
    'citation_note', 'raw_text_synthesized', 'first_author_only', 'crossref_doi_asserted_by', 'extraction_confidence',
    'cited_volume', 'cited_first_page', 'cited_last_page', 'cited_issue', 'number', 'doi_source', 'deposit_source',
)


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    return str(value)


def reference_input(reference: Dict[str, Any]) -> Dict[str, Any]:
    """The fields of *reference* that verification reads, JSON-safe.

    A title read from the DOI record is stored as it was parsed, so a
    re-verification repeats the repair instead of trusting it.
    """
    reference = dict(reference)
    restore_parsed_fields(reference)
    return {
        key: _json_safe(reference.get(key))
        for key in _REFERENCE_INPUT_KEYS
        if reference.get(key) not in (None, '', [], {})
    }


def reference_from_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild the reference a row was made from, for re-verification.

    Rows written since 3.4.2 carry ``reference_input``; older rows are
    rebuilt from their ``ref_*`` and ``raw_text`` columns.
    """
    stored = row.get('reference_input')
    if isinstance(stored, dict) and stored:
        reference = json.loads(json.dumps(stored))
        # Empty fields were not stored; the checkers expect the keys.
        for key, empty in (('title', ''), ('authors', []), ('year', None), ('venue', ''), ('journal', ''),
                           ('url', ''), ('doi', ''), ('raw_text', '')):
            reference.setdefault(key, empty)
        reference.setdefault('type', 'non-arxiv' if (reference['title'] or reference['doi']) else 'other')
        return reference
    authors = row.get('ref_authors') or []
    if isinstance(authors, str):
        authors = [name.strip() for name in authors.split(';') if name.strip()]
    reference: Dict[str, Any] = {
        'title': row.get('ref_title') or '',
        'authors': list(authors),
        'year': row.get('ref_year'),
        'venue': row.get('ref_venue') or '',
        'journal': row.get('ref_venue') or '',
        'raw_text': row.get('raw_text') or '',
        'extraction_confidence': row.get('extraction_confidence') or 'normal',
    }
    reference['doi'] = row.get('ref_doi') or ''
    reference['url'] = row.get('ref_url') or ''
    if row.get('ref_volume'):
        reference['cited_volume'] = str(row['ref_volume'])
    if row.get('ref_issue'):
        reference['cited_issue'] = str(row['ref_issue'])
    if row.get('ref_first_page'):
        reference['cited_first_page'] = str(row['ref_first_page'])
    if row.get('ref_url'):
        match = re.search(r'pubmed\.ncbi\.nlm\.nih\.gov/(\d{5,9})', str(row['ref_url']))
        if match:
            reference['pmid'] = match.group(1)
    arxiv_id = row.get('ref_arxiv_id') or ''
    if arxiv_id and 'arxiv.org' in str(row.get('ref_url') or '').lower():
        reference['type'] = 'arxiv'
    else:
        reference['type'] = 'non-arxiv' if (reference['title'] or reference.get('doi')) else 'other'
    return reference


#: Row columns that a re-verification replaces. Everything before ``outcome``
#: (paper context, parsed reference fields, reference type) is kept as it was.
VERIFICATION_COLUMNS = tuple(REFERENCE_COLUMNS[REFERENCE_COLUMNS.index('outcome'):])


#: ``failed(...)`` reasons meaning the source refused scripted requests (a
#: bot-check page instead of an API answer), not that it was briefly
#: unavailable: asking again while it refuses gives the same answer.
REFUSED_FAILURE_REASONS = frozenset({'non_json_response'})


def row_failed_answers(row: Dict[str, Any]) -> Dict[str, str]:
    """``{source: reason}`` for each ``failed(...)`` answer in the row's source_answers."""
    from refchecker.utils.source_trace import parse_source_answers
    answers = parse_source_answers(row.get('source_answers') or '')
    return {name: entry.get('reason', '') for name, entry in answers.items() if entry.get('state') == STATE_FAILED}


def row_has_failed_answer(row: Dict[str, Any], ignore_sources: Iterable[str] = ()) -> bool:
    """True when a source could not answer for this row (``failed(...)`` in source_answers).

    Failures of the sources in *ignore_sources* do not count.
    """
    ignored = set(ignore_sources)
    return any(name not in ignored for name in row_failed_answers(row))


def merge_retried_row(old: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, Any]:
    """*old* with its verification columns replaced by those of *new*."""
    merged = dict(old)
    for key in VERIFICATION_COLUMNS:
        merged[key] = new.get(key)
    # The verification columns, and so the outcomes, follow the new schema.
    merged['schema_version'] = new.get('schema_version', old.get('schema_version'))
    if old.get('title_repaired_from_doi') or new.get('title_repaired_from_doi'):
        # The repair decides the title, authors and journal shown.
        for key in ('ref_title', 'ref_authors', 'ref_venue'):
            merged[key] = new.get(key)
    if 'reference_input' in new and 'reference_input' not in old:
        merged['reference_input'] = new['reference_input']
    return merged


def paper_context_from_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """The ``paper_context`` argument of :func:`build_reference_row`, from an existing row."""
    return {
        'paper_id': row.get('paper_id', ''),
        'input_spec': row.get('input_spec', ''),
        'paper_title': row.get('paper_title', ''),
        'paper_year': row.get('paper_year'),
        'paper_venue': row.get('paper_venue', ''),
        'paper_url': row.get('paper_url', ''),
        'extraction_method': row.get('extraction_method', ''),
        'strata': {key[len('stratum_'):]: value for key, value in row.items() if key.startswith('stratum_')},
    }


def apply_flag(row: Dict[str, Any]) -> None:
    """Set ``flagged``/``flag_basis`` from the outcome and hallucination verdict.

    A flag marks a *candidate* for manual review, never a finding:

    * ``hallucination_likely`` — the shared hallucination policy (deterministic
      rules, or the LLM/web-search stage when enabled) returned LIKELY.
    * ``not_found`` — every queried source answered and none had the work, and
      the policy did not clear it (verdict is not UNLIKELY).
    * ``not_indexed_expected`` — the same, for a citation with a feature of
      works the sources often do not hold. It stays flagged, under its own
      basis, because a fabricated citation can carry that feature.

    ``indeterminate`` and ``not_a_public_work`` references are never flagged.
    """
    verdict = (row.get('hallucination_verdict') or '').upper()
    if verdict == 'LIKELY':
        row['flagged'], row['flag_basis'] = True, 'hallucination_likely'
    elif row.get('outcome') in UNMATCHED_OUTCOMES and verdict != 'UNLIKELY':
        row['flagged'], row['flag_basis'] = True, row['outcome']
    else:
        row['flagged'], row['flag_basis'] = False, ''


def apply_final_assessment(row: Dict[str, Any], error_entry: Optional[Dict[str, Any]], llm_stage: bool = False) -> None:
    """Fold the final hallucination assessment of an error entry into a row."""
    if not error_entry:
        return
    assessment = error_entry.get('hallucination_assessment') or {}
    if assessment:
        row['hallucination_verdict'] = str(assessment.get('verdict') or '').upper()
        row['hallucination_explanation'] = str(assessment.get('explanation') or '')
        web_search = assessment.get('web_search') or {}
        source = str(assessment.get('source') or '')
        if llm_stage or source.startswith('deep_hallucination'):
            row['deciding_stage'] = STAGE_WEB_SEARCH if (web_search or source.startswith('deep_hallucination')) else STAGE_LLM
        link = assessment.get('link') or ''
        if link:
            row['evidence_url'] = link
    if error_entry.get('_resolved_unverified_by_hallucination') and row.get('outcome') != OUTCOME_VERIFIED:
        row['outcome'] = OUTCOME_VERIFIED
        row['outcome_reason'] = row['outcome_reason_text'] = ''
        row['verdict'] = 'verified'
        row['matched_source'] = error_entry.get('matched_database') or row.get('matched_source') or 'web search'
        row['matched_url'] = error_entry.get('ref_verified_url') or row.get('matched_url') or ''
        row['evidence_url'] = row['matched_url'] or row.get('evidence_url', '')
        row['error_codes'] = [code for code in row.get('error_codes') or [] if code != 'unverified']
    apply_flag(row)


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------

def _rate(numerator: int, denominator: int) -> Optional[float]:
    return round(numerator / denominator, 6) if denominator else None


def summarize_paper(paper: Dict[str, Any], rows: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Fill per-paper counts from its reference rows."""
    outcomes = Counter(row.get('outcome') for row in rows)
    paper = dict(paper)
    paper.update({
        'n_references': len(rows),
        'n_academic_like': sum(1 for row in rows if row.get('academic_like')),
        'n_low_confidence': sum(1 for row in rows if row.get('extraction_confidence') == 'low'),
        'n_verified': outcomes.get(OUTCOME_VERIFIED, 0),
        'n_not_found': outcomes.get(OUTCOME_NOT_FOUND, 0),
        'n_indeterminate': outcomes.get(OUTCOME_INDETERMINATE, 0),
        'n_not_checked': outcomes.get(OUTCOME_NOT_CHECKED, 0),
        'n_not_a_public_work': outcomes.get(OUTCOME_NOT_PUBLIC, 0),
        'n_not_indexed_expected': outcomes.get(OUTCOME_NOT_INDEXED, 0),
        'n_with_errors': sum(1 for row in rows if any(code != 'unverified' for code in row.get('error_codes') or [])),
        'n_flagged': sum(1 for row in rows if row.get('flagged')),
        'n_flagged_academic_like': sum(1 for row in rows if row.get('flagged') and row.get('academic_like')),
    })
    return paper


def _aggregate(papers: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    ok = [paper for paper in papers if paper.get('status') == PAPER_STATUS_OK]
    refs_all = sum(int(paper.get('n_references') or 0) for paper in ok)
    refs_academic = sum(int(paper.get('n_academic_like') or 0) for paper in ok)
    flagged_all = sum(int(paper.get('n_flagged') or 0) for paper in ok)
    flagged_academic = sum(int(paper.get('n_flagged_academic_like') or 0) for paper in ok)
    indeterminate = sum(int(paper.get('n_indeterminate') or 0) for paper in ok)
    return {
        'papers_total': len(papers),
        'papers_ok': len(ok),
        'papers_failed': sum(1 for paper in papers if paper.get('status') == PAPER_STATUS_FAILED),
        'papers_no_references': sum(1 for paper in papers if paper.get('status') == PAPER_STATUS_NO_REFERENCES),
        'references_all': refs_all,
        'references_academic_like': refs_academic,
        'references_low_extraction_confidence': sum(int(paper.get('n_low_confidence') or 0) for paper in ok),
        'verified': sum(int(paper.get('n_verified') or 0) for paper in ok),
        'not_found': sum(int(paper.get('n_not_found') or 0) for paper in ok),
        'indeterminate': indeterminate,
        'not_checked': sum(int(paper.get('n_not_checked') or 0) for paper in ok),
        'not_a_public_work': sum(int(paper.get('n_not_a_public_work') or 0) for paper in ok),
        'not_indexed_expected': sum(int(paper.get('n_not_indexed_expected') or 0) for paper in ok),
        # Comparable with not_found before schema 6.
        'not_found_or_not_indexed': sum(
            int(paper.get('n_not_found') or 0) + int(paper.get('n_not_indexed_expected') or 0) for paper in ok),
        'with_metadata_errors': sum(int(paper.get('n_with_errors') or 0) for paper in ok),
        'flagged_all': flagged_all,
        'flagged_academic_like': flagged_academic,
        'flag_rate_all_references': _rate(flagged_all, refs_all),
        'flag_rate_academic_like': _rate(flagged_academic, refs_academic),
        'indeterminate_share': _rate(indeterminate, refs_all),
        'papers_with_ge1_flag': sum(1 for paper in ok if int(paper.get('n_flagged') or 0) >= 1),
        'papers_with_ge2_flags': sum(1 for paper in ok if int(paper.get('n_flagged') or 0) >= 2),
        'papers_with_ge4_flags': sum(1 for paper in ok if int(paper.get('n_flagged') or 0) >= 4),
        'repeated_references': sum(int(paper.get('n_repeated_references') or 0) for paper in ok),
    }


def _is_unmatched(row: Dict[str, Any]) -> bool:
    return row.get('outcome') in UNMATCHED_OUTCOMES or row.get('outcome') == OUTCOME_INDETERMINATE


def build_summary(papers: Sequence[Dict[str, Any]], rows: Iterable[Dict[str, Any]]) -> Dict[str, Any]:
    """Overall, per-venue/year and per-extraction-method summary tables."""
    rows = list(rows)
    by_stratum: Dict[Tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    by_method: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for paper in papers:
        venue = str(paper.get('paper_venue') or '')
        year = str(paper.get('paper_year') or '')
        by_stratum[(venue, year)].append(paper)
        by_method[str(paper.get('extraction_method') or '')].append(paper)

    excluded = Counter()
    for row in rows:
        if not row.get('academic_like'):
            excluded[f"not_academic_like:{row.get('reference_type')}"] += 1
        if row.get('outcome') == OUTCOME_NOT_CHECKED:
            excluded['not_checked'] += 1
        if row.get('outcome') == OUTCOME_NOT_PUBLIC:
            excluded['not_a_public_work'] += 1
        if row.get('outcome') == OUTCOME_INDETERMINATE:
            excluded['indeterminate'] += 1
        if not row.get('ref_title'):
            excluded['no_title_parsed'] += 1
        if row.get('extraction_confidence') == 'low':
            excluded['low_extraction_confidence'] += 1
            if row.get('flagged'):
                excluded['flagged_with_low_extraction_confidence'] += 1

    from refchecker.utils.source_trace import parse_source_answers
    source_counts: Dict[str, Counter] = defaultdict(Counter)
    unmatched_source_counts: Dict[str, Counter] = defaultdict(Counter)
    for row in rows:
        for name, entry in parse_source_answers(row.get('source_answers') or '').items():
            source_counts[name][entry.get('state', '')] += 1
            if row.get('outcome') in UNMATCHED_OUTCOMES or row.get('outcome') == OUTCOME_INDETERMINATE:
                unmatched_source_counts[name][entry.get('state', '')] += 1

    strata = []
    for (venue, year), members in sorted(by_stratum.items()):
        entry = {'venue': venue, 'year': year}
        entry.update(_aggregate(members))
        strata.append(entry)
    methods = []
    for method, members in sorted(by_method.items()):
        entry = {'extraction_method': method}
        entry.update(_aggregate(members))
        methods.append(entry)

    return {
        'schema_version': SCHEMA_VERSION,
        'generated_at': utc_now(),
        'overall': {**_aggregate(papers),
                    # Of papers_failed: no source could be asked for the reference list (rate limit, outage).
                    'papers_source_unavailable': sum(1 for paper in papers if is_transient_failure(paper.get('failure_reason')))},
        'by_venue_year': strata,
        'by_extraction_method': methods,
        'by_reference_type': dict(sorted(Counter(row.get('reference_type') for row in rows).items())),
        'flag_basis_counts': dict(sorted(Counter(row.get('flag_basis') for row in rows if row.get('flagged')).items())),
        # What each source answered, over all references and over the
        # unmatched ones (not_found + indeterminate) that the K rule decides.
        'source_answer_counts': {name: dict(sorted(counts.items())) for name, counts in sorted(source_counts.items())},
        'source_answer_counts_unmatched': {
            name: dict(sorted(counts.items())) for name, counts in sorted(unmatched_source_counts.items())
        },
        'excluded_or_qualified_references': dict(sorted(excluded.items())),
        # What the cited page and DOI of the unmatched references gave, and
        # how many references of each journal could be tested at all.
        'place_result_counts_unmatched': dict(sorted(Counter(
            row['place_result'] for row in rows if row.get('place_result') and _is_unmatched(row)).items())),
        'place_testability_by_journal': count_by_journal(rows, _is_unmatched),
        'notes': [
            'Flags are candidates for manual review, not findings of fabrication.',
            'Report both denominators: all references and academic-paper-like references.',
            'Indeterminate references could not be checked (a source failed); they are never flagged.',
            'not_found excludes not_indexed_expected; not_found_or_not_indexed is their sum, comparable with '
            'not_found in exports before schema 6. References that describe no public work are counted apart.',
            'Rates from PDF-extracted references are inflated by extraction artefacts; stratify by extraction_method.',
        ],
    }


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def _csv_value(value: Any) -> Any:
    if value is None:
        return ''
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (list, tuple)):
        if value and isinstance(value[0], dict):
            return '; '.join(f"{item.get('name', '')}:{item.get('reason', '')}".rstrip(':') for item in value)
        return '; '.join(str(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def write_csv(path: str, rows: Iterable[Dict[str, Any]], columns: Sequence[str]) -> None:
    rows = list(rows)
    extra = sorted({key for row in rows for key in row if key.startswith('stratum_')})
    fieldnames = list(columns) + [name for name in extra if name not in columns]
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            writer.writerow({name: _csv_value(row.get(name)) for name in fieldnames})
    os.replace(tmp_path, path)


def read_jsonl(path: str) -> List[Dict[str, Any]]:
    """Read a JSONL file, skipping a torn final line from a killed run."""
    records: List[Dict[str, Any]] = []
    if not os.path.exists(path):
        return records
    # errors='replace': a kill can cut the last line inside a character.
    with open(path, 'r', encoding='utf-8', errors='replace') as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                logger.warning('Skipping unreadable line in %s (interrupted write)', path)
    return records


def _write_json(path: str, payload: Dict[str, Any]) -> None:
    tmp_path = path + '.tmp'
    with open(tmp_path, 'w', encoding='utf-8') as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False, default=str)
        handle.write('\n')
    os.replace(tmp_path, path)


def git_revision() -> str:
    """Commit SHA of this build.

    An installed wheel carries the SHA it was built from in
    ``refchecker._build_info`` (written by ``build_package.py`` and the
    release workflow). A source checkout without that file asks git.
    Returns '' when neither is available.
    """
    try:
        from refchecker._build_info import GIT_SHA  # type: ignore[import-not-found]
        if GIT_SHA:
            return str(GIT_SHA)
    except Exception:
        pass
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        result = subprocess.run(
            ['git', '-C', here, 'rev-parse', 'HEAD'], capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    except Exception:
        pass
    return ''


class ResearchExport:
    """Incremental writer for the research export.

    Files (``PREFIX`` is the ``--research-export`` value):

    ``PREFIX.references.jsonl``  one row per reference, appended per paper
    ``PREFIX.papers.jsonl``      one row per paper, appended per paper
    ``PREFIX.references.csv``    same rows as CSV, rewritten at finalize
    ``PREFIX.papers.csv``        per-paper table, rewritten at finalize
    ``PREFIX.summary.json``      overall / venue-year / method tables
    ``PREFIX.summary.csv``       the venue-year table as CSV
    ``PREFIX.journals.csv``      per journal: how many cited places could be tested, and the results
    ``PREFIX.manifest.json``     run manifest (config, versions, counts)
    ``PREFIX.checkpoint.jsonl``  resume state: finished papers
    ``PREFIX.partial.jsonl``     resume state: single references, until the run is complete

    Rows are flushed and fsynced after every paper. A paper that was not
    finished is written again on resume, from the stored results of its
    references (``refchecker.core.reference_journal``).
    """

    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        directory = os.path.dirname(os.path.abspath(prefix))
        os.makedirs(directory, exist_ok=True)
        self.references_jsonl = prefix + '.references.jsonl'
        self.papers_jsonl = prefix + '.papers.jsonl'
        self.references_csv = prefix + '.references.csv'
        self.papers_csv = prefix + '.papers.csv'
        self.summary_json = prefix + '.summary.json'
        self.summary_csv = prefix + '.summary.csv'
        self.journals_csv = prefix + '.journals.csv'
        self.manifest_json = prefix + '.manifest.json'
        self.checkpoint_jsonl = prefix + '.checkpoint.jsonl'
        self.partial_jsonl = prefix + '.partial.jsonl'
        self._lock = threading.Lock()

    def reconcile(self, completed_specs: Iterable[str]) -> int:
        """Drop rows for papers that are not in the resume checkpoint.

        A paper whose rows were written but whose checkpoint entry was not
        (killed in between) will be re-run; its stale rows are removed first
        so no reference is counted twice. Returns the number of papers kept.
        """
        keep = set(completed_specs)
        papers = [paper for paper in read_jsonl(self.papers_jsonl) if paper.get('input_spec') in keep]
        latest: Dict[str, Dict[str, Any]] = {}
        for paper in papers:
            latest[paper.get('input_spec')] = paper
        kept_specs = set(latest)
        rows = [row for row in read_jsonl(self.references_jsonl) if row.get('input_spec') in kept_specs]
        with self._lock:
            self._rewrite(self.papers_jsonl, list(latest.values()))
            self._rewrite(self.references_jsonl, rows)
        return len(kept_specs)

    @staticmethod
    def _rewrite(path: str, records: Sequence[Dict[str, Any]]) -> None:
        tmp_path = path + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8') as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + '\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)

    @staticmethod
    def _append(path: str, records: Sequence[Dict[str, Any]]) -> None:
        with open(path, 'a', encoding='utf-8') as handle:
            for record in records:
                handle.write(json.dumps(record, ensure_ascii=False, default=str) + '\n')
            handle.flush()
            os.fsync(handle.fileno())

    def replace_all(self, papers: Sequence[Dict[str, Any]], rows: Sequence[Dict[str, Any]]) -> None:
        """Rewrite both JSONL files (after --retry-indeterminate replaced rows)."""
        with self._lock:
            self._rewrite(self.references_jsonl, rows)
            self._rewrite(self.papers_jsonl, papers)

    def write_paper(self, paper: Dict[str, Any], rows: Sequence[Dict[str, Any]]) -> None:
        """Append one finished paper. References first, then the paper row."""
        with self._lock:
            if rows:
                self._append(self.references_jsonl, rows)
            self._append(self.papers_jsonl, [paper])

    def load(self) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        papers = read_jsonl(self.papers_jsonl)
        known = {paper.get('input_spec') for paper in papers}
        rows = [row for row in read_jsonl(self.references_jsonl) if row.get('input_spec') in known]
        return papers, rows

    def sort(self, specs: Sequence[str]) -> None:
        """Put papers and rows in the order of the paper list.

        Papers finish in any order, so without this the files of a run that was
        stopped and resumed would differ from those of one that was not.
        """
        order = {spec: position for position, spec in enumerate(specs)}

        def position(record: Dict[str, Any]) -> int:
            return order.get(record.get('input_spec'), len(order))

        papers, rows = self.load()
        ordered_papers, ordered_rows = sorted(papers, key=position), sorted(rows, key=position)
        if ordered_papers != papers or ordered_rows != rows:
            self.replace_all(ordered_papers, ordered_rows)

    def finalize(self) -> Dict[str, Any]:
        """Write CSV tables and summaries from what is on disk."""
        papers, rows = self.load()
        write_csv(self.references_csv, rows, REFERENCE_COLUMNS)
        write_csv(self.papers_csv, papers, PAPER_COLUMNS)
        summary = build_summary(papers, rows)
        _write_json(self.summary_json, summary)
        strata_columns = ['venue', 'year'] + [key for key in _aggregate([]).keys()]
        write_csv(self.summary_csv, summary['by_venue_year'], strata_columns)
        write_csv(self.journals_csv, summary['place_testability_by_journal'], JOURNAL_COLUMNS)
        return summary

    def write_manifest(self, manifest: Dict[str, Any]) -> None:
        _write_json(self.manifest_json, manifest)

    def read_manifest(self) -> Dict[str, Any]:
        if not os.path.exists(self.manifest_json):
            return {}
        try:
            with open(self.manifest_json, 'r', encoding='utf-8') as handle:
                return json.load(handle)
        except (OSError, json.JSONDecodeError):
            return {}


# ---------------------------------------------------------------------------
# Run state shared by the bulk workers
# ---------------------------------------------------------------------------

_SECRET_KEY_RE = re.compile(r'(api[_-]?key|token|secret|password)', re.IGNORECASE)


def redact_config(config: Dict[str, Any]) -> Dict[str, Any]:
    """Copy *config* with credentials replaced by a presence marker."""
    redacted: Dict[str, Any] = {}
    for key, value in config.items():
        if isinstance(value, dict):
            redacted[key] = redact_config(value)
        elif _SECRET_KEY_RE.search(str(key)):
            redacted[key] = '<set>' if value else None
        else:
            redacted[key] = value
    return redacted


_API_COUNT_KEYS = ('success', 'no_match', 'error', 'throttled', 'not_applicable', 'skipped', 'failure')


class ResearchRun:
    """Research-mode state attached to the root checker and its bulk workers.

    Holds the options that change behaviour (structured sources, the
    not-found policy, deterministic mode), collects per-paper rows from the
    workers, and writes the export and manifest. With ``export_prefix=None``
    it still enables DOI/PMID/PMCID/OpenAlex inputs but writes nothing.
    """

    def __init__(
        self,
        export_prefix: Optional[str] = None,
        structured_sources: Sequence[str] = (),
        min_negative_sources: int = 0,
        no_llm: bool = False,
        retry_failed: Any = False,
        seed: Optional[int] = None,
        retry_indeterminate: bool = False,
        retry_sources: Sequence[str] = (),
        config: Optional[Dict[str, Any]] = None,
        strata: Optional[Dict[str, Dict[str, str]]] = None,
        progress_stream: Any = None,
        progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
        contact_email: Optional[str] = None,
        ncbi_api_key: Optional[str] = None,
        embedded: bool = False,
        not_found_sources: Sequence[str] = (),
        progress_only: bool = False,
        supplied_lists: Optional[Dict[str, Any]] = None,
    ) -> None:
        #: Reference lists the user supplied, by paper (refchecker.core.reference_lists).
        self.supplied_lists = dict(supplied_lists or {})
        self.export = ResearchExport(export_prefix) if export_prefix else None
        self.structured_sources = tuple(structured_sources)
        self.min_negative_sources = int(min_negative_sources or 0)
        # --not-found-sources: only negatives from these sources count toward K.
        self.not_found_sources = tuple(not_found_sources or ())
        self.no_llm = bool(no_llm)
        # '' (off), 'all' or 'transient'; truthy when on, so older callers
        # that pass a bool keep working.
        self.retry_failed = normalize_retry_failed(retry_failed)
        # --retry-indeterminate: on resume, re-verify the references whose
        # source_answers hold a failed(...) answer (see bulk_pipeline).
        self.retry_indeterminate = bool(retry_indeterminate or retry_sources)
        #: --retry-sources: re-verify only the references where one of these failed.
        self.retry_sources = tuple(retry_sources or ())
        self.retry_indeterminate_stats: Dict[str, Any] = {}
        self.seed = seed
        self.config = dict(config or {})
        self.strata = dict(strata or {})
        self.progress_stream = progress_stream
        # Hooks for an embedding host (the web UI): a progress sink, a stop
        # flag polled before each paper, and per-run contact details that are
        # applied on the worker thread (never written to the manifest).
        self.progress_callback = progress_callback
        self.should_stop = should_stop
        self.contact_email = contact_email or None
        self.ncbi_api_key = ncbi_api_key or None
        # Embedded runs share a process with other work: leave logging alone.
        self.embedded = bool(embedded)
        # --progress-only: nothing that is printed says what was found.
        self.progress_only = bool(progress_only)
        #: Set once the run was asked to stop; see refchecker.core.run_control.
        self.cancelled = False
        self.stop_reason: Optional[str] = None
        #: The --retry-indeterminate pass ended before all its references were asked again.
        self.retry_cut_short = False
        self.started_at = utc_now()
        self.session_id = uuid.uuid4().hex[:12]
        self._start_clock = time.perf_counter()
        self._lock = threading.Lock()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._trace_by_key: Dict[Any, Dict[str, Any]] = {}
        self._worker_checkers: List[Any] = []
        self.papers_failed = 0
        self.papers_done = 0
        self.papers_no_references = 0
        self.references_done = 0
        self.input_specs: List[str] = []
        self.resumed_papers = 0
        self.resumed_failed = 0
        self.resumed_no_references = 0
        self.resumed_references = 0
        #: References done and known over all sessions, and the speed of this one.
        self.progress = RunProgress()
        self._papers_completed = 0
        self._papers_total = 0
        self._line_clock = self._callback_clock = self._start_clock
        # perf_counter time of the last manifest write; while running, the
        # manifest is refreshed every MANIFEST_REFRESH_SECONDS so a session
        # that is killed still shows how far it got.
        self._manifest_written_clock: Optional[float] = None
        # --retry-indeterminate progress: start of the pass, last stderr line.
        self._retry_started_clock: Optional[float] = None
        self._retry_line_clock: Optional[float] = None
        self._retry_speed = Throughput()
        self._retry_reported = 0

    # -- checkpoint -------------------------------------------------------
    @property
    def checkpoint_path(self) -> Optional[str]:
        return self.export.checkpoint_jsonl if self.export else None

    def stop_requested(self) -> bool:
        """True once the run was asked to stop (no new paper or reference is started).

        ``should_stop`` returns the reason, or True for a host that has only one.
        """
        if self.cancelled:
            return True
        if self.should_stop is not None:
            try:
                reason = self.should_stop()
            except Exception:
                reason = None
            if reason:
                self.stop_reason = reason if isinstance(reason, str) else REASON_CANCELLED
                self.cancelled = True
        return self.cancelled

    @property
    def stop_exit_code(self) -> int:
        return EXIT_CODE_INTERRUPTED if self.stop_reason in (None, REASON_CANCELLED) else EXIT_CODE_STOPPED

    # -- worker side ------------------------------------------------------
    def register_worker(self, checker: Any) -> None:
        with self._lock:
            self._worker_checkers.append(checker)

    def remember_trace(self, cache_key: Any, trace: Optional[Dict[str, Any]]) -> None:
        if cache_key is not None and trace:
            with self._lock:
                self._trace_by_key.setdefault(cache_key, trace)

    def recall_trace(self, cache_key: Any) -> Optional[Dict[str, Any]]:
        if cache_key is None:
            return None
        with self._lock:
            return self._trace_by_key.get(cache_key)

    def stage_paper(self, index: int, paper: Dict[str, Any], rows: List[Dict[str, Any]],
                    entries: List[Optional[Dict[str, Any]]]) -> None:
        """Hold a verified paper until its hallucination review is final."""
        with self._lock:
            self._pending[index] = {'paper': paper, 'rows': rows, 'entries': entries}

    # -- main-loop side ---------------------------------------------------
    def complete_paper(self, index: int, fallback_paper: Dict[str, Any], llm_entries: Sequence[Dict[str, Any]] = ()) -> Dict[str, Any]:
        """Finalize one paper's rows and write them. Returns the paper row."""
        with self._lock:
            staged = self._pending.pop(index, None)
        llm_ids = {id(entry) for entry in llm_entries}
        if staged:
            paper, rows, entries = staged['paper'], staged['rows'], staged['entries']
            for row, entry in zip(rows, entries):
                apply_final_assessment(row, entry, llm_stage=id(entry) in llm_ids if entry is not None else False)
            merged = dict(fallback_paper)
            merged.update({key: value for key, value in paper.items() if value not in (None, '')})
            paper = merged
        else:
            paper, rows = dict(fallback_paper), []
        if paper.get('status') == PAPER_STATUS_OK and not rows:
            paper['status'] = PAPER_STATUS_NO_REFERENCES
            paper['failure_reason'] = paper.get('failure_reason') or describe_extraction_failure(
                None, paper.get('extraction_method'), llm_available=not self.no_llm)
        paper = summarize_paper(paper, rows)
        paper['completed_at'] = utc_now()
        if self.export:
            self.export.write_paper(paper, rows)
        with self._lock:
            self.papers_done += 1
            self.references_done += len(rows)
            if paper['status'] == PAPER_STATUS_FAILED:
                self.papers_failed += 1
            elif paper['status'] == PAPER_STATUS_NO_REFERENCES:
                self.papers_no_references += 1
        self.progress.finish_paper(str(paper.get('input_spec') or index), len(rows))
        self._refresh_running_manifest()
        return paper

    def _refresh_running_manifest(self) -> None:
        """Rewrite the manifest while running, at most every MANIFEST_REFRESH_SECONDS.

        Only a clean exit wrote the session's counts before, so a killed
        session read as if it had processed nothing.
        """
        if not self.export:
            return
        now = time.perf_counter()
        last = self._manifest_written_clock
        if last is not None and now - last < MANIFEST_REFRESH_SECONDS:
            return
        try:
            self.write_manifest('running')
        except Exception as exc:  # the export must never stop the run
            logger.debug('Could not refresh the research manifest: %s', exc)
            self._manifest_written_clock = now

    def restore_counters(self, resumed: Sequence[Any], unfinished: Optional[Mapping[str, Tuple[int, int]]] = None) -> None:
        """Seed the progress counters from what a resumed run already holds.

        *unfinished* gives, per unfinished paper, the references stored and the length of its list.

        Counts come from the export's own paper rows when there is an export
        (each status in its own bucket), else from the bulk checkpoint, where
        a paper without references and a failed one both carry fatal_error.
        """
        self.resumed_papers = len(resumed)
        if self.export:
            specs = {getattr(item, 'input_spec', None) for item in resumed}
            papers = [paper for paper in read_jsonl(self.export.papers_jsonl)
                      if paper.get('input_spec') in specs]
            self.resumed_failed = sum(1 for p in papers if p.get('status') == PAPER_STATUS_FAILED)
            self.resumed_no_references = sum(
                1 for p in papers if p.get('status') == PAPER_STATUS_NO_REFERENCES)
            finished = {p['input_spec']: int(p.get('n_references') or 0) for p in papers}
        else:
            self.resumed_failed = sum(1 for item in resumed if getattr(item, 'fatal_error', False))
            self.resumed_no_references = 0
            finished = {item.input_spec: int(getattr(item, 'references_processed', 0) or 0) for item in resumed}
        self.resumed_references = sum(finished.values())
        self.progress.restore(finished, unfinished or {})

    def report_retry_progress(self, done: int, total: int, recovered: int,
                              papers_done: int, papers_total: int, final: bool = False) -> None:
        """Progress of the --retry-indeterminate pass (references re-verified).

        Without it the pass printed nothing between its first and last line,
        which on a large export looks the same as a hang. The callback payload
        keeps the paper counters (the web UI replaces the whole payload) and
        adds ``phase='retry_indeterminate'`` and the ``retry_*`` fields. The
        stderr line is written at most every RETRY_PROGRESS_SECONDS.
        """
        now = time.perf_counter()
        if self._retry_started_clock is None:
            self._retry_started_clock = now
        spent = now - self._retry_started_clock
        self._retry_speed.add(done - self._retry_reported)
        self._retry_reported = done
        eta_seconds = 0.0 if done >= total else self._retry_speed.eta_seconds(total - done)
        payload = self._paper_progress_payload(self.resumed_papers + self.papers_done, len(self.input_specs) or 0)
        payload.update({
            'phase': 'retry_indeterminate',
            'retry_done': done, 'retry_total': total, 'retry_recovered': recovered,
            'retry_papers_done': papers_done, 'retry_papers_total': papers_total,
            'eta_seconds': round(eta_seconds, 1) if eta_seconds is not None else None,
        })
        if self.progress_callback is not None:
            try:
                self.progress_callback(payload)
            except Exception as exc:
                logger.debug('Research progress callback failed: %s', exc)
        stream = self.progress_stream
        last = self._retry_line_clock
        if stream is None or (not final and last is not None and now - last < RETRY_PROGRESS_SECONDS):
            return
        self._retry_line_clock = now
        eta = '' if final else format_eta(eta_seconds)
        try:
            stream.write(
                f'[refchecker] retry-indeterminate {done}/{total} refs  recovered={recovered} '
                f'papers {papers_done}/{papers_total} elapsed {int(spent)}s{eta}\n'
            )
            stream.flush()
        except Exception:
            pass

    def _paper_progress_payload(self, completed: int, total: int) -> Dict[str, Any]:
        return {
            'completed': completed,
            'total': total,
            'failed': self.papers_failed + self.resumed_failed,
            'no_references': self.papers_no_references + self.resumed_no_references,
            'references': self.progress.done,
            'references_known': self.progress.known,
            'rate_limited': self.rate_limited_calls(),
            'elapsed_seconds': round(time.perf_counter() - self._start_clock, 1),
        }

    def rate_limited_calls(self) -> int:
        """Requests of this session that a source refused because of its rate limit."""
        return sum(int(counts.get('throttled') or 0) for counts in self.api_call_counts().values())

    def begin_progress(self, completed: int, total: int) -> None:
        self._papers_completed, self._papers_total = completed, total
        self._line_clock = time.perf_counter()

    def report_progress(self, completed: int, total: int) -> None:
        """A paper is finished: one progress line on stderr (stdout stays parseable)."""
        self._papers_completed, self._papers_total = completed, total
        self._call_back()
        # Without an export the result of each paper is printed, which shows the progress too.
        if self.export or self.progress_only:
            self._write_line()

    def heartbeat(self) -> None:
        """Called about once a second: progress within papers, and a line when none was written for a while."""
        self.stop_requested()
        now = time.perf_counter()
        if now - self._callback_clock >= CALLBACK_SECONDS:
            self._call_back()
        if now - self._line_clock >= LINE_SECONDS:
            self._write_line()

    def _call_back(self) -> None:
        self._callback_clock = time.perf_counter()
        if self.progress_callback is None:
            return
        try:
            payload = self._paper_progress_payload(self._papers_completed, self._papers_total)
            eta_seconds = self.progress.eta_seconds(self._papers_total)
            payload['eta_seconds'] = round(eta_seconds, 1) if eta_seconds is not None else None
            self.progress_callback(payload)
        except Exception as exc:
            logger.debug('Research progress callback failed: %s', exc)

    def _write_line(self) -> None:
        self._line_clock = now = time.perf_counter()
        if self.progress_stream is None:
            return
        limited = self.rate_limited_calls()
        try:
            self.progress_stream.write(
                f'[refchecker] {self._papers_completed}/{self._papers_total} papers  '
                f'failed={self.papers_failed + self.resumed_failed} '
                f'no_refs={self.papers_no_references + self.resumed_no_references} '
                f'refs={self.progress.done}/{self.progress.known} '
                + (f'rate_limited={limited} ' if limited else '')
                + f'elapsed {int(now - self._start_clock)}s{format_eta(self.progress.eta_seconds(self._papers_total))}\n'
            )
            self.progress_stream.flush()
        except Exception:
            pass

    # -- manifest ---------------------------------------------------------
    def api_call_counts(self) -> Dict[str, Dict[str, Any]]:
        totals: Dict[str, Dict[str, Any]] = {}
        for checker in list(self._worker_checkers):
            hybrid = getattr(checker, 'non_arxiv_checker', None)
            for name, stats in (getattr(hybrid, 'api_stats', None) or {}).items():
                # success: returned a record; no_match: answered without one;
                # error: could not answer (throttled is the rate-limited part);
                # not_applicable / skipped: not called. 'failure' is kept for
                # older manifests and counts every call without a record.
                bucket = totals.setdefault(name, {key: 0 for key in _API_COUNT_KEYS})
                for key in _API_COUNT_KEYS:
                    bucket[key] += int(stats.get(key, 0) or 0)
        try:
            from refchecker.core.corpus import corpus_api_call_counts
            for host, counts in corpus_api_call_counts().items():
                totals[f'corpus:{host}'] = {'success': counts.get('ok', 0), 'failure': counts.get('failed', 0), 'throttled': 0}
        except Exception:
            pass
        return totals

    def llm_usage(self) -> Dict[str, Any]:
        try:
            from refchecker.llm import usage_tracker
            return dict(usage_tracker.snapshot(None) or {})
        except Exception as exc:
            logger.debug('LLM usage unavailable: %s', exc)
        return {}

    def build_manifest(self, status: str, summary: Optional[Dict[str, Any]] = None, exit_code: Optional[int] = None) -> Dict[str, Any]:
        from refchecker.__version__ import __version__
        from refchecker.core.corpus import hash_specs

        previous = self.export.read_manifest() if self.export else {}
        sessions = list(previous.get('sessions') or [])
        session = {
            'session_id': self.session_id,
            # Per session, so a resume after an upgrade is visible.
            'tool_version': __version__,
            'git_sha': git_revision(),
            'started_at': self.started_at,
            'updated_at': utc_now(),
            'ended_at': utc_now() if status != 'running' else None,
            'status': status,
            'exit_code': exit_code,
            'papers_resumed_from_checkpoint': self.resumed_papers,
            'papers_processed_this_session': self.papers_done,
            # Lookups made for papers an earlier session had begun, used again.
            'references_reused': self.progress.reused,
            'api_calls': self.api_call_counts(),
            'llm_usage': {} if self.no_llm else self.llm_usage(),
        }
        if self.cancelled:
            session['stop_reason'] = self.stop_reason
        if self.retry_indeterminate:
            session['retry_indeterminate'] = dict(self.retry_indeterminate_stats)
            if self.retry_sources:
                session['retry_indeterminate']['retry_sources'] = list(self.retry_sources)
        if sessions and sessions[-1].get('session_id') == self.session_id:
            sessions[-1] = session
        else:
            for earlier in sessions:
                if earlier.get('status') == 'running':
                    # It never wrote a final status: killed or crashed.
                    earlier['status'] = 'aborted'
            if sessions and sessions[-1].get('status') == 'aborted':
                # The checkpoint knows how many papers the aborted session
                # finished; its own count may be stale (last refresh) or 0
                # (manifests written before the running refresh).
                last = sessions[-1]
                from_checkpoint = self.resumed_papers - int(last.get('papers_resumed_from_checkpoint') or 0)
                if from_checkpoint > int(last.get('papers_processed_this_session') or 0):
                    last['papers_processed_this_session'] = from_checkpoint
                    last['papers_processed_from_checkpoint'] = True
            sessions.append(session)
        llm_config = self.config.get('llm') or {}
        manifest = {
            'schema_version': SCHEMA_VERSION,
            'tool': 'refchecker',
            'tool_version': __version__,
            'git_sha': git_revision(),
            'status': status,
            'first_started_at': previous.get('first_started_at') or self.started_at,
            'last_updated_at': utc_now(),
            'deterministic_no_llm': self.no_llm,
            'llm_calls_possible': not self.no_llm and bool(llm_config.get('provider')),
            'model_ids': {
                'extraction': None if self.no_llm else llm_config.get('model') or llm_config.get('provider'),
                'hallucination': None if self.no_llm else (llm_config.get('hallucination_model') or llm_config.get('hallucination_provider')),
            },
            'seed': self.seed,
            'input_list_sha256': hash_specs(self.input_specs),
            'input_count': len(self.input_specs),
            'structured_sources': list(self.structured_sources),
            'extra_sources': list(self.config.get('extra_sources') or []),
            'thresholds': {
                'not_found_min_negative_sources': self.min_negative_sources,
                'not_found_sources': list(self.not_found_sources),
                'not_found_rule': self.not_found_rule(),
                'domain_limited_sources': sorted(DOMAIN_LIMITED_SOURCES),
                'academic_like_types': sorted(ACADEMIC_TYPES),
            },
            'config': redact_config(self.config),
            'sessions': sessions,
        }
        if self.supplied_lists:
            from refchecker.core.reference_lists import describe
            manifest['supplied_reference_lists'] = describe(
                {spec: self.supplied_lists[spec] for spec in self.input_specs if spec in self.supplied_lists})
        if summary:
            manifest['counts'] = summary.get('overall')
            manifest['excluded_or_qualified_references'] = summary.get('excluded_or_qualified_references')
            manifest['by_extraction_method'] = [
                {key: entry.get(key) for key in ('extraction_method', 'papers_total', 'references_all')}
                for entry in summary.get('by_extraction_method') or []
            ]
        return manifest

    def not_found_rule(self) -> str:
        if not self.min_negative_sources:
            return 'strict: any failed source lookup makes an unmatched reference indeterminate'
        among = (f" among {', '.join(self.not_found_sources)}" if self.not_found_sources else '')
        return (f'relaxed: not_found when at least {self.min_negative_sources} sources{among} answered negatively '
                '(not-applicable and skipped sources never count)')

    def write_manifest(self, status: str, summary: Optional[Dict[str, Any]] = None, exit_code: Optional[int] = None) -> None:
        if self.export:
            self.export.write_manifest(self.build_manifest(status, summary=summary, exit_code=exit_code))
            self._manifest_written_clock = time.perf_counter()

    def exit_code(self) -> int:
        """Shared scheme: 0 all ok, 2 some papers failed, 3 no paper yielded references."""
        if self.export:
            papers, _rows = self.export.load()
            not_ok = sum(1 for paper in papers if paper.get('status') != PAPER_STATUS_OK)
            return run_exit_code(not_ok, len(papers), partial_failure_code=EXIT_CODE_PARTIAL_FAILURE)
        # No export, no per-paper table: the caller applies the same rule to the
        # checker's shared extraction-failure records.
        return EXIT_CODE_OK
