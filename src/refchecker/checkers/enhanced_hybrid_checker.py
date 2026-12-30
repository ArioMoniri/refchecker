#!/usr/bin/env python3
"""
Enhanced Hybrid Reference Checker with Multiple API Sources

This module provides an improved hybrid reference checker that intelligently combines
multiple API sources for optimal reliability and performance. It replaces Google Scholar
with more reliable alternatives while maintaining backward compatibility.

New API Integration Priority:
1. Local Semantic Scholar Database (fastest, offline)
2. Semantic Scholar API (reliable, good coverage)  
3. OpenAlex API (excellent reliability, replaces Google Scholar)
4. CrossRef API (best for DOI-based verification)
5. Google Scholar (final fallback, kept for legacy support)

Usage:
    from enhanced_hybrid_checker import EnhancedHybridReferenceChecker
    
    checker = EnhancedHybridReferenceChecker(
        semantic_scholar_api_key="your_key",
        db_path="path/to/db.sqlite",
        contact_email="your@email.com"
    )
    
    verified_data, errors, url = checker.verify_reference(reference)
"""

import logging
import os
import random
import re
import requests
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from importlib import import_module
from typing import Dict, List, Tuple, Optional, Any

from refchecker.core.place_check import LATEST_START
from refchecker.utils.database_config import DATABASE_LABELS, DATABASE_LOOKUP_ORDER
from refchecker.utils.reference_fixups import fixup_reference_fields
from refchecker.utils.doi_utils import construct_doi_url, is_valid_doi_format, normalize_doi
from refchecker.utils.semantic_scholar_http import SKIP_RATE_LIMIT_PAUSE, yield_to_pause
from refchecker.utils import source_trace as _query_log
from refchecker.utils.source_trace import (
    STATE_FAILED,
    STATE_FOUND,
    STATE_MATCHED,
    STATE_NEGATIVE,
    STATE_NOT_APPLICABLE,
    STATE_SKIPPED,
    SourceUnavailableError,
    normalize_failure_reason,
)

logger = logging.getLogger(__name__)

#: ``_try_api`` failure type of a Semantic Scholar lookup that yielded to a
#: 429 pause instead of waiting (recorded as ``skipped(rate_limit_pause)``).
FAILURE_PAUSED = 'paused'
#: Why a source was not asked: PubMed's record agrees with the citation in every field.
SKIP_CONFIRMED = 'confirmed_by_pubmed'


def _venue_text(venue: Any) -> str:
    """Flatten a venue value to plain text.

    Venue fields don't always arrive as strings. Semantic Scholar returns
    ``journal`` as an object (``{'name': ..., 'volume': ...}``) and Crossref
    returns ``container-title`` as a list, so code that fell back from an empty
    ``venue`` to ``journal`` could hand a dict to string comparisons. That
    raised ``AttributeError: 'dict' object has no attribute 'strip'`` inside the
    wrong-paper check, which the caller recorded as a checker failure — the
    reference was reported unverified even though the database had matched it.
    """
    if venue is None:
        return ''
    if isinstance(venue, str):
        return venue.strip()
    if isinstance(venue, dict):
        for key in ('name', 'title', 'container-title', 'fullName', 'display_name'):
            value = venue.get(key)
            if value:
                return _venue_text(value)
        return ''
    if isinstance(venue, (list, tuple)):
        for item in venue:
            text = _venue_text(item)
            if text:
                return text
        return ''
    return str(venue).strip()


class EnhancedHybridReferenceChecker:
    """
    Enhanced hybrid reference checker with multiple API sources for improved reliability
    """

    def _initialize_checker(self, module_name: str, class_name: str, log_name: str,
                            *args: Any, error_level: str = 'warning', **kwargs: Any) -> Any:
        """Initialize an optional checker and keep logging behavior consistent."""
        try:
            module = import_module(f'.{module_name}', package=__package__)
            checker_class = getattr(module, class_name)
            checker = checker_class(*args, **kwargs)
            logger.debug(f"Enhanced Hybrid: {log_name} initialized")
            return checker
        except Exception as exc:
            log_message = f"Enhanced Hybrid: Failed to initialize {log_name}: {exc}"
            if error_level == 'error':
                logger.error(log_message)
            else:
                logger.warning(log_message)
            return None
    
    #: No place lookup starts later than this many seconds after the search for a reference began (None: no limit).
    place_latest_start: Optional[float] = LATEST_START

    def __init__(self, semantic_scholar_api_key: Optional[str] = None,
                 db_path: Optional[str] = None,
                 db_paths: Optional[Dict[str, str]] = None,
                 contact_email: Optional[str] = None,
                 paperclip_api_key: Optional[str] = None,
                 enable_openalex: bool = True,
                 enable_crossref: bool = True,
                 enable_arxiv_citation: bool = True,
                 enable_acl_anthology: bool = True,
                 enable_paperclip: Optional[bool] = None,
                 debug_mode: bool = False,
                 cache_dir: Optional[str] = None,
                 enable_pubmed: bool = True,
                 ncbi_api_key: Optional[str] = None,
                 extra_sources: Any = None):
        """
        Initialize the enhanced hybrid reference checker
        
        Args:
            semantic_scholar_api_key: Optional API key for Semantic Scholar
            paperclip_api_key: Optional API key for Paperclip secondary verification
            db_path: Optional path to local Semantic Scholar database
            contact_email: Email for polite pool access to APIs
            enable_openalex: Whether to use OpenAlex API
            enable_crossref: Whether to use CrossRef API
            enable_arxiv_citation: Whether to use ArXiv Citation checker as authoritative source
            enable_acl_anthology: Whether to use ACL Anthology API
            debug_mode: Whether to enable debug logging
            enable_pubmed: Whether to search PubMed (NCBI E-utilities)
            ncbi_api_key: NCBI API key (default: NCBI_API_KEY); raises the
                PubMed limit from 3 to 10 requests per second
            extra_sources: Names of optional sources to ask last (none by
                default; see refchecker.checkers.extra_sources)
        """
        self.contact_email = contact_email
        self.debug_mode = debug_mode
        
        # Initialize ArXiv Citation checker (authoritative source for ArXiv papers)
        self.arxiv_citation = None
        if enable_arxiv_citation:
            self.arxiv_citation = self._initialize_checker(
                'arxiv_citation', 'ArXivCitationChecker', 'ArXiv Citation checker'
            )
        
        # Initialize local database checkers (S2 first, then optional additional DBs)
        resolved_db_paths = dict(db_paths or {})
        if db_path and 's2' not in resolved_db_paths:
            resolved_db_paths['s2'] = db_path
        self.db_paths = resolved_db_paths

        self.local_db = None  # Backward-compat alias for S2 local DB
        self.local_db_checkers: List[Tuple[str, str, Any]] = []
        for db_name in DATABASE_LOOKUP_ORDER:
            db_file = resolved_db_paths.get(db_name)
            if not db_file:
                continue
            checker_key = f'local_{db_name}'
            checker_label = DATABASE_LABELS.get(db_name, db_name.upper())
            checker = self._initialize_checker(
                'local_semantic_scholar',
                'LocalNonArxivReferenceChecker',
                f'local {checker_label} database',
                db_path=db_file,
                database_label=checker_label,
                database_key=checker_key,
                error_level='error',
            )
            if checker is None:
                raise RuntimeError(
                    f"Failed to open local {checker_label} database at {db_file}. "
                    f"Check that the file exists and contains a valid 'papers' table."
                )
            self.local_db_checkers.append((checker_key, checker_label, checker))
            if db_name == 's2':
                self.local_db = checker
            logger.debug(f"Enhanced Hybrid: Local {checker_label} database enabled at {db_file}")
        
        # Initialize Semantic Scholar API
        self.semantic_scholar = self._initialize_checker(
            'semantic_scholar', 'NonArxivReferenceChecker', 'Semantic Scholar API',
            api_key=semantic_scholar_api_key, error_level='error'
        )
        
        # Initialize OpenAlex API
        self.openalex = None
        if enable_openalex:
            self.openalex = self._initialize_checker(
                'openalex', 'OpenAlexReferenceChecker', 'OpenAlex API', email=contact_email
            )
        
        # Initialize CrossRef API
        self.crossref = None
        if enable_crossref:
            self.crossref = self._initialize_checker(
                'crossref', 'CrossRefReferenceChecker', 'CrossRef API', email=contact_email
            )
        
        # Initialize OpenReview checker
        self.openreview = self._initialize_checker(
            'openreview_checker', 'OpenReviewReferenceChecker', 'OpenReview checker'
        )
        
        # Initialize DBLP checker (curated CS bibliography, strong for conferences)
        self.dblp = self._initialize_checker(
            'dblp', 'DBLPReferenceChecker', 'DBLP checker', email=contact_email
        )
        
        # Initialize ACL Anthology checker (NLP/CL bibliography)
        self.acl_anthology = None
        if enable_acl_anthology:
            self.acl_anthology = self._initialize_checker(
                'acl_anthology', 'ACLAnthologyReferenceChecker', 'ACL Anthology checker',
                email=contact_email
            )

        self.official_proceedings = self._initialize_checker(
            'official_proceedings',
            'OfficialProceedingsChecker',
            'official proceedings checker',
        )
        self.institutional_reports = self._initialize_checker(
            'institutional_reports',
            'InstitutionalReportsChecker',
            'institutional reports checker',
        )

        # DataCite checker: free, unauthenticated fallback for DOIs
        # registered through DataCite (Zenodo, Figshare, OSF, Dryad, …)
        # rather than CrossRef. CrossRef/OpenAlex/Semantic Scholar only
        # inconsistently index DataCite-registered DOIs, which was the
        # largest false-positive source identified in the "Detecting
        # Hallucinated and Suspicious Citations" study (arXiv:2607.22693)
        # — always enabled since it's a last-resort, DOI-gated check.
        self.datacite = self._initialize_checker(
            'datacite', 'DataCiteChecker', 'DataCite API'
        )

        # PubMed (NCBI E-utilities): MEDLINE-indexed medical literature,
        # including older and DOI-less articles the other indexes miss.
        # Consulted early for biomedical-looking references and as a last
        # resort for any other reference before it is reported unverified.
        self.pubmed = None
        if enable_pubmed:
            self.pubmed = self._initialize_checker(
                'pubmed', 'PubMedReferenceChecker', 'PubMed checker',
                email=contact_email or os.getenv('REFCHECKER_CONTACT_EMAIL') or None,
                api_key=ncbi_api_key,
            )

        # Paperclip is an OPTIONAL secondary tier — biomedical full-text
        # corpus (PMC, bioRxiv, medRxiv) plus arXiv. Auth-gated.
        #
        # Activation: enable_paperclip defaults to "auto" — when None,
        # the tier turns itself on if PAPERCLIP_API_KEY is present in
        # the environment. Callers that explicitly want it off (e.g.
        # offline tests) pass False; callers that always want it on
        # despite a missing key (e.g. testing the dry-run path) pass
        # True. End users only need to set the API key — no constructor
        # flag, no pip install — and the tier activates on the next
        # run.
        if enable_paperclip is None:
            enable_paperclip = bool(paperclip_api_key or os.environ.get('PAPERCLIP_API_KEY'))
        self.paperclip = None
        if enable_paperclip:
            self.paperclip = self._initialize_checker(
                'paperclip', 'PaperclipReferenceChecker', 'Paperclip secondary checker',
                api_key=paperclip_api_key
            )
            if self.paperclip is not None and not getattr(self.paperclip, 'enabled', False):
                # _initialize_checker succeeded but PAPERCLIP_API_KEY was
                # missing or the SDK isn't installed — drop the instance
                # so the fallback list doesn't try a permanently-disabled
                # checker.
                logger.debug("Paperclip instance created but not enabled; dropping")
                self.paperclip = None
        
        # Google Scholar removed - using more reliable APIs only

        # Propagate cache_dir to all sub-checkers for API response caching
        self.cache_dir = cache_dir
        all_local_checkers = [checker for _, _, checker in self.local_db_checkers]
        for checker in (self.arxiv_citation, *all_local_checkers, self.semantic_scholar,
                        self.openalex, self.crossref, self.openreview, self.dblp,
                        self.acl_anthology, self.paperclip, self.datacite,
                        self.official_proceedings, self.pubmed):
            if checker is not None:
                checker.cache_dir = cache_dir

        # Track API performance for adaptive selection
        self.api_stats = {
            'arxiv_citation': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'semantic_scholar': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'openalex': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'crossref': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'openreview': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'dblp': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'acl_anthology': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'paperclip': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'pubmed': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'official_proceedings': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'institutional_reports': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            'datacite': {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
        }
        for checker_key, _, _ in self.local_db_checkers:
            self.api_stats.setdefault(
                checker_key,
                {'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0},
            )
        # 'failure' above counts every call without a match. These count what
        # each call actually returned: a valid answer without a match, a call
        # that could not get an answer, and a source that was not asked.
        for stats in self.api_stats.values():
            stats.update({'no_match': 0, 'error': 0, 'not_applicable': 0, 'skipped': 0})
        
        # Track failed API calls for retry logic - OPTIMIZED CONFIGURATION
        self.retry_base_delay = 1  # Base delay for retrying throttled APIs (seconds)
        self.retry_backoff_factor = 1.5  # Exponential backoff multiplier
        self.max_retry_delay = 20  # Maximum delay cap in seconds
        
        # Per-API concurrency semaphores for bulk mode.
        # Each API independently limits its own concurrent calls, so a 429
        # backoff on one API doesn't block calls to other APIs.
        # local_db has no limit (instant), ArXiv is rate-limited to 1 (3s gap),
        # others allow moderate parallelism.
        self._api_semaphores: Dict[str, threading.Semaphore] = {
            'arxiv_citation': threading.Semaphore(2),   # ArXiv has 3s rate gap
            'semantic_scholar': threading.Semaphore(3),  # moderate parallelism
            'crossref': threading.Semaphore(3),
            'openalex': threading.Semaphore(3),
            'dblp': threading.Semaphore(2),
            'openreview': threading.Semaphore(2),
            'acl_anthology': threading.Semaphore(2),
            # Conservative concurrency cap for Paperclip — pricing /
            # rate limits aren't publicly documented, so hold at 2 to
            # avoid burst-hammering the service in bulk mode.
            'paperclip': threading.Semaphore(2),
            # PubMed requests are also spaced per host (3/s, 10/s with a key).
            'pubmed': threading.Semaphore(3),
        }
        for checker_key, _, _ in self.local_db_checkers:
            self._api_semaphores.setdefault(checker_key, threading.Semaphore(100))

        # Cumulative timing accumulators (wall-clock seconds per API, thread-safe)
        self._api_total_time: Dict[str, float] = {k: 0.0 for k in self.api_stats}
        self._api_sem_wait_time: Dict[str, float] = {k: 0.0 for k in self.api_stats}
        self._api_retry_sleep_time: float = 0.0
        self._api_time_lock = threading.Lock()

        self.extra_sources: Dict[str, Any] = {}
        self.enable_extra_sources(extra_sources)

    def enable_extra_sources(self, names: Any) -> None:
        """Ask these optional sources as well (replaces an earlier choice).

        Raises ``ValueError`` for a name that is not offered.
        """
        from refchecker.checkers.extra_sources import EXTRA_SOURCES, parse_extra_sources
        chosen: Dict[str, Any] = {}
        for name in parse_extra_sources(names):
            source = EXTRA_SOURCES[name]
            checker = self._initialize_checker(source.module, source.class_name, source.label)
            if checker is None:
                continue
            checker.cache_dir = self.cache_dir
            chosen[name] = checker
            self.api_stats.setdefault(name, {
                'success': 0, 'failure': 0, 'avg_time': 0, 'throttled': 0,
                'no_match': 0, 'error': 0, 'not_applicable': 0, 'skipped': 0,
            })
            self._api_total_time.setdefault(name, 0.0)
            self._api_sem_wait_time.setdefault(name, 0.0)
            self._api_semaphores.setdefault(name, threading.Semaphore(1))
        self.extra_sources = chosen
    
    def _update_api_stats(self, api_name: str, success: bool, duration: float):
        """Update API performance statistics"""
        if api_name in self.api_stats:
            stats = self.api_stats[api_name]
            if success:
                stats['success'] += 1
            else:
                stats['failure'] += 1
            
            # Update average time (simple moving average)
            total_calls = stats['success'] + stats['failure']
            stats['avg_time'] = ((stats['avg_time'] * (total_calls - 1)) + duration) / total_calls

    @staticmethod
    def _append_attempted_api(attempted_apis: List[str], api_name: str) -> None:
        """Track unique checker attempts in first-seen order."""
        if api_name and api_name not in attempted_apis:
            attempted_apis.append(api_name)

    # -- per-source answers ------------------------------------------------
    #
    # Each verification records what every source it considered actually
    # returned (see refchecker.utils.source_trace): matched, found, negative,
    # failed(<reason>), not_applicable or skipped. The record lives in a
    # thread-local for the verification in flight; work submitted to a pool
    # is wrapped with _bind_trace so it writes to the same record.

    def _trace_local(self) -> threading.local:
        local = self.__dict__.get('_source_trace_local')
        if local is None:
            local = self.__dict__.setdefault('_source_trace_local', threading.local())
        return local

    def _note_source_answer(self, api_name: str, state: str, reason: str = '') -> None:
        """Record *state* for *api_name* in the verification running on this thread."""
        if not api_name:
            return
        answers = getattr(self._trace_local(), 'answers', None)
        if answers is None:
            return
        previous = answers.get(api_name)
        # A record once returned stays recorded; otherwise the latest call
        # (for example a successful retry after a rate limit) wins.
        if previous and previous.get('state') in (STATE_FOUND, STATE_MATCHED) and state not in (STATE_FOUND, STATE_MATCHED):
            return
        answers[api_name] = {'state': state, 'reason': reason or ''}

    def _bind_trace(self, fn):
        """Wrap *fn* so that, on a pool thread, it records into this thread's answers."""
        answers = getattr(self._trace_local(), 'answers', None)
        other_works = getattr(self._trace_local(), 'other_works', None)
        queries = _query_log.current_query_log()

        def run(*args, **kwargs):
            local = self._trace_local()
            previous = getattr(local, 'answers', None)
            previous_works = getattr(local, 'other_works', None)
            local.answers, local.other_works = answers, other_works
            previous_queries = _query_log.bind_query_log(queries)
            try:
                return fn(*args, **kwargs)
            finally:
                local.answers, local.other_works = previous, previous_works
                _query_log.bind_query_log(previous_queries)
        return run

    def _bump_stat(self, api_name: str, key: str) -> None:
        stats = self.__dict__.get('api_stats', {}).get(api_name)
        if stats is not None:
            stats[key] = stats.get(key, 0) + 1

    @staticmethod
    def _source_not_applicable(api_instance: Any, reference: Dict[str, Any]) -> Optional[str]:
        """The checker's reason it cannot hold *reference*, or None when it can be asked."""
        probe = getattr(type(api_instance), 'not_applicable_reason', None)
        if not callable(probe):
            return None
        try:
            reason = api_instance.not_applicable_reason(reference)
        except Exception as exc:
            logger.debug("Applicability check failed for %s: %s", type(api_instance).__name__, exc)
            return None
        return reason if isinstance(reason, str) and reason else None

    @staticmethod
    def _source_unavailable(api_instance: Any) -> Optional[str]:
        reason = getattr(api_instance, 'unavailable_reason', None)
        return reason if isinstance(reason, str) and reason else None

    def _answered_attempts(self, attempted_apis: List[str]) -> List[str]:
        """*attempted_apis* without the sources that were not actually called."""
        answers = getattr(self._trace_local(), 'answers', None) or {}
        return [
            name for name in attempted_apis
            if (answers.get(name) or {}).get('state') not in (STATE_NOT_APPLICABLE, STATE_SKIPPED)
        ]

    def _source_counts(self, attempted_apis: List[str], failed_apis: List[Dict[str, Any]]) -> Tuple[int, int]:
        """``(sources_checked, sources_negative)`` for an unverified result.

        Checked: sources actually called. Negative: called sources that gave
        a valid answer without a match (not failed, not skipped).
        """
        called = self._answered_attempts(attempted_apis)
        failed_names = {api['name'] for api in failed_apis if api.get('active', True)}
        return len(called), len([name for name in called if name not in failed_names])

    def _call_direct(self, api_name: str, api_instance: Any, reference: Dict[str, Any],
                     attempted_apis: List[str], failed_apis: List[Dict[str, Any]]):
        """Ask a fallback checker that is called without retries (DataCite, report indexes).

        Returns ``(verified_data, errors, url)`` on a match, else None. A source
        that cannot hold the reference is recorded as not applicable and not
        called; a failed call is recorded as a failure, never as "not found".
        """
        reason = self._source_not_applicable(api_instance, reference)
        if reason:
            self._note_source_answer(api_name, STATE_NOT_APPLICABLE, reason)
            self._bump_stat(api_name, 'not_applicable')
            return None
        self._append_attempted_api(attempted_apis, api_name)
        start = time.time()
        failure_type = ''
        detail = ''
        try:
            data, errors, url = api_instance.verify_reference(reference)
        except requests.exceptions.Timeout as exc:
            failure_type, detail, data, errors, url = 'timeout', str(exc), None, [], None
        except requests.exceptions.RequestException as exc:
            failure_type, detail, data, errors, url = 'server_error', str(exc), None, [], None
        except Exception as exc:
            failure_type, detail, data, errors, url = 'other', str(exc), None, [], None
        if not failure_type:
            api_failures = [err for err in errors or [] if err.get('error_type') == 'api_failure']
            if api_failures and not data:
                detail = str(api_failures[0].get('error_details') or '')
                failure_type = str(api_failures[0].get('failure_type') or 'throttled')
        self._update_api_stats(api_name, bool(data), time.time() - start)
        if failure_type:
            logger.debug("Enhanced Hybrid: %s check failed: %s", api_name, detail)
            self._bump_stat(api_name, 'error')
            failed_apis.append({
                'name': api_name,
                'instance': api_instance,
                'failure_type': failure_type,
                'failure_detail': self._format_failure_detail(api_name, failure_type, detail or None),
                'active': True,
            })
            self._note_source_answer(api_name, STATE_FAILED, normalize_failure_reason(failure_type))
            return None
        if data:
            self._note_source_answer(api_name, STATE_FOUND)
            return data, errors, url
        self._bump_stat(api_name, 'no_match')
        self._note_source_answer(api_name, STATE_NEGATIVE)
        return None

    def set_contact_credentials(self, email: Optional[str] = None, ncbi_api_key: Optional[str] = None) -> None:
        """Use a per-run contact e-mail / NCBI key for the NCBI requests of this checker."""
        pubmed = getattr(self, 'pubmed', None)
        if pubmed is not None and hasattr(pubmed, 'set_contact'):
            pubmed.set_contact(email=email, api_key=ncbi_api_key)

    def _format_api_name(self, api_name: str) -> str:
        """Convert internal checker names into user-facing labels."""
        if api_name.startswith('local_'):
            local_key = api_name.replace('local_', '')
            label = DATABASE_LABELS.get(local_key)
            if label:
                return f'local {label} DB'
        return {
            'arxiv_citation': 'ArXiv',
            'semantic_scholar': 'Semantic Scholar',
            'openalex': 'OpenAlex',
            'crossref': 'CrossRef',
            'dblp': 'DBLP',
            'openreview': 'OpenReview',
            'acl_anthology': 'ACL Anthology',
            'pubmed': 'PubMed',
            'datacite': 'DataCite',
            'europe_pmc': 'Europe PMC',
            'open_library': 'Open Library',
        }.get(api_name, api_name.replace('_', ' '))

    def _annotate_match_source(
        self,
        verified_data: Optional[Dict[str, Any]],
        api_name: str,
        api_instance: Any,
    ) -> Optional[Dict[str, Any]]:
        """Attach the matched checker/database to the verified payload."""
        if not isinstance(verified_data, dict):
            return verified_data
        local_label = getattr(api_instance, 'database_label', None)
        if not isinstance(local_label, str) or not local_label.strip():
            local_label = None
        matched_label = local_label or self._format_api_name(api_name)
        verified_data.setdefault('_matched_checker', api_name)
        verified_data.setdefault('_matched_database', matched_label)
        return verified_data

    def _iter_local_db_checkers(self) -> List[Tuple[str, str, Any]]:
        """Return configured local DB checkers, honoring legacy test setup."""
        # TODO: remove legacy `self.local_db` fallback after dependent tests are
        # fully migrated to assert against `local_db_checkers`.
        if self.local_db_checkers:
            return self.local_db_checkers
        if self.local_db is not None:
            return [('local_s2', 'Semantic Scholar', self.local_db)]
        return []

    def _local_db_miss_is_authoritative(self, local_checker: Any) -> bool:
        """Whether a local S2 miss may suppress the Semantic Scholar API call.

        Skipping the API on a miss is only sound against a fully ingested
        snapshot. A database that is still being built answers "not found" for
        everything it hasn't reached yet, which would silently turn coverage
        gaps into unverified references.
        """
        checker_reports_coverage = getattr(local_checker, 'has_complete_coverage', None)
        if not callable(checker_reports_coverage):
            return True
        try:
            if checker_reports_coverage():
                return True
        except Exception as e:
            logger.debug("Could not read local DB coverage state: %s", e)
            return True
        logger.debug(
            "Enhanced Hybrid: local S2 database is still being built; "
            "querying the Semantic Scholar API instead of trusting the miss"
        )
        return False

    def _format_failure_detail(self, api_name: str, failure_type: str,
                               detail: Optional[str] = None) -> str:
        """Create a short, specific checker failure description."""
        api_label = self._format_api_name(api_name)
        cleaned_detail = ' '.join(str(detail).split()) if detail else ''
        if cleaned_detail:
            if cleaned_detail.lower().startswith(api_label.lower()):
                return cleaned_detail
            return f'{api_label}: {cleaned_detail}'

        fallback_details = {
            'timeout': f'{api_label}: request timed out',
            'throttled': f'{api_label}: rate limited or temporarily unavailable',
            'server_error': f'{api_label}: server error',
            'other': f'{api_label}: unexpected checker error',
        }
        return fallback_details.get(failure_type, f'{api_label}: verification failed')

    @staticmethod
    def _url_failure_message(subreason: str, web_url: str) -> str:
        """Describe why a cited URL did not confirm the reference.

        The distinction matters: a page we were blocked from reading tells us
        nothing about its contents, so reporting it as a mismatch states a
        conclusion that was never actually checked.
        """
        subreason = subreason or ''
        if 'non-existent' in subreason:
            return f'Non-existent web page: {web_url}'
        if 'could not be accessed' in subreason:
            why = re.search(r'\(.+\)$', subreason)
            return f"Cited URL could not be accessed to confirm the reference{f' {why[0]}' if why else ''}: {web_url}"
        if 'URL references paper' in subreason:
            return f'Paper not verified but URL references paper: {web_url}'
        return f'Cited URL does not reference this paper: {web_url}'

    def _build_unverified_error_details(self, attempted_apis: List[str],
                                        failed_apis: List[Dict[str, Any]]) -> str:
        """Summarize which checkers returned no match versus which failed."""
        failed_api_names = {failed_api['name'] for failed_api in failed_apis}
        negative_attempts = [
            self._format_api_name(api_name)
            for api_name in self._answered_attempts(attempted_apis)
            if api_name not in failed_api_names
        ]
        failure_details = [
            failed_api.get('failure_detail') or self._format_failure_detail(
                failed_api['name'],
                failed_api.get('failure_type', 'other'),
            )
            for failed_api in failed_apis
        ]

        if negative_attempts and failure_details:
            return (
                f"Paper not found by any checker; no match in {', '.join(negative_attempts)}; "
                f"checker failures: {'; '.join(failure_details)}"
            )
        if negative_attempts:
            return f"Paper not found by any checker; no match in {', '.join(negative_attempts)}"
        if failure_details:
            return f"All available checkers failed: {'; '.join(failure_details)}"
        return 'Paper not found by any checker'
    
    def _try_s2_yielding(self, reference: Dict[str, Any]):
        """Ask Semantic Scholar without waiting out a 429 pause.

        Returns ``_try_api``'s tuple; ``failure_type`` is ``FAILURE_PAUSED``
        when Semantic Scholar is paused (or answered this lookup with a
        429), in which case the source is recorded as
        ``skipped(rate_limit_pause)`` and nothing is added to the failures.
        The caller asks the other sources and calls :meth:`_try_api` again
        (which waits and retries as usual) only if none verified the
        reference, so a lookup that would decide an unverified reference is
        never dropped.
        """
        with yield_to_pause():
            return self._try_api('semantic_scholar', self.semantic_scholar, reference)

    def _try_api(self, api_name: str, api_instance: Any, reference: Dict[str, Any], is_retry: bool = False) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str], bool, str, str]:
        """
        Try to verify reference with a specific API and track performance.
        
        Uses per-API semaphores so different APIs don't block each other.
        A 429 backoff on Semantic Scholar won't prevent ArXiv or DB lookups.
        
        Returns:
            Tuple of (verified_data, errors, url, success, failure_type, failure_detail)
            failure_type can be: 'none', 'not_found', 'throttled', 'timeout', 'other'
        """
        if not api_instance:
            return None, [], None, False, 'none', ''

        # A source that cannot hold this reference, or cannot answer at all,
        # is not called and does not count as a negative answer.
        not_applicable = self._source_not_applicable(api_instance, reference)
        if not_applicable:
            self._note_source_answer(api_name, STATE_NOT_APPLICABLE, not_applicable)
            self._bump_stat(api_name, 'not_applicable')
            return None, [], None, False, 'none', ''
        unavailable = self._source_unavailable(api_instance)
        if unavailable:
            self._note_source_answer(api_name, STATE_SKIPPED, unavailable)
            self._bump_stat(api_name, 'skipped')
            return None, [], None, False, 'none', ''

        # Acquire per-API semaphore (limits concurrent calls to this specific API)
        sem = self._api_semaphores.get(api_name)
        sem_wait_start = time.time()
        if sem is not None:
            sem.acquire()
        sem_wait = time.time() - sem_wait_start
        
        start_time = time.time()
        failure_type = 'none'
        
        try:
            verified_data, errors, url = api_instance.verify_reference(reference)
            duration = time.time() - start_time
            
            # Check if we got API failure errors indicating retryable failure
            api_failure_errors = [err for err in errors if err.get('error_type') == 'api_failure']
            if api_failure_errors and str(api_failure_errors[0].get('failure_type') or '') == SKIP_RATE_LIMIT_PAUSE:
                # Semantic Scholar is paused after a 429 and this lookup was
                # asked not to wait (see _try_s2_yielding): not called, so
                # not a failure and not a negative answer.
                self._bump_stat(api_name, 'skipped')
                self._note_source_answer(api_name, STATE_SKIPPED, SKIP_RATE_LIMIT_PAUSE)
                return None, [], None, False, FAILURE_PAUSED, ''
            if api_failure_errors:
                # This is a retryable API failure, not a verification result
                self._update_api_stats(api_name, False, duration)
                self._bump_stat(api_name, 'error')
                api_failure_detail = api_failure_errors[0].get('error_details', 'temporary API failure')
                logger.debug(f"Enhanced Hybrid: {api_name} API failed in {duration:.2f}s: {api_failure_detail}")
                # The checker names what went wrong after its own retries
                # (rate_limited / server_error / timeout / error); older
                # checkers that do not are taken as rate limited.
                reason = normalize_failure_reason(str(api_failure_errors[0].get('failure_type') or 'throttled'))
                failure_type = {
                    'rate_limited': 'throttled', 'server_error': 'server_error', 'timeout': 'timeout',
                }.get(reason, 'other')
                if failure_type == 'throttled':
                    self.api_stats[api_name]['throttled'] += 1
                self._note_source_answer(api_name, STATE_FAILED, reason)
                return None, [], None, False, failure_type, self._format_failure_detail(
                    api_name,
                    failure_type,
                    api_failure_detail,
                )
            
            # Consider it successful if we found data or verification errors (i.e., we could verify something)
            success = verified_data is not None or len(errors) > 0
            self._update_api_stats(api_name, success, duration)

            if success:
                # v0.7.63 (Allen 2021 vs Zhang 2010): wrong-paper rejection.
                # When a checker title-matched to a paper with a HUGE year gap
                # AND zero author-surname overlap, it's almost certainly the
                # WRONG paper (Semantic Scholar's /paper/search/match returns
                # the most-cited paper sharing the title, regardless of year
                # or author). Reject the candidate so the next API in the
                # priority list (or the local DB) gets a chance. Skip this
                # for DOI/ArXiv-anchored matches — those identifiers are
                # authoritative and any year/author mismatch is a real
                # error we want to surface, not a wrong-paper drift.
                if self._is_wrong_paper_match(reference, verified_data, errors, api_name):
                    logger.debug(
                        f"Enhanced Hybrid: {api_name} returned wrong-paper match "
                        f"(year+author both off) — rejecting and falling through to next API"
                    )
                    self._bump_stat(api_name, 'no_match')
                    self._note_source_answer(api_name, STATE_NEGATIVE)
                    return None, [], None, False, 'not_found', ''
                if self._is_another_work(reference, verified_data, api_name):
                    self._bump_stat(api_name, 'no_match')
                    self._note_source_answer(api_name, STATE_NEGATIVE)
                    return None, [], None, False, 'not_found', ''
                verified_data = self._annotate_match_source(verified_data, api_name, api_instance)
                self._note_source_answer(api_name, STATE_FOUND)
                retry_info = " (retry)" if is_retry else ""
                logger.debug(f"Enhanced Hybrid: {api_name} successful in {duration:.2f}s{retry_info}, URL: {url}")
                return verified_data, errors, url, True, 'none', ''
            else:
                logger.debug(f"Enhanced Hybrid: {api_name} found no results in {duration:.2f}s")
                self._bump_stat(api_name, 'no_match')
                self._note_source_answer(api_name, STATE_NEGATIVE)
                return None, [], None, False, 'not_found', ''

        except SourceUnavailableError as e:
            # The source cannot answer any query (e.g. its search page is
            # rendered client-side): not a failure of this lookup, and not
            # a negative answer either.
            self._bump_stat(api_name, 'skipped')
            self._note_source_answer(api_name, STATE_SKIPPED, str(e) or 'unavailable')
            logger.debug(f"Enhanced Hybrid: {api_name} unavailable: {e}")
            return None, [], None, False, 'none', ''

        except requests.exceptions.Timeout as e:
            duration = time.time() - start_time
            self._update_api_stats(api_name, False, duration)
            self._bump_stat(api_name, 'error')
            self._note_source_answer(api_name, STATE_FAILED, 'timeout')
            failure_type = 'timeout'
            logger.debug(f"Enhanced Hybrid: {api_name} timed out in {duration:.2f}s: {e}")
            return None, [], None, False, failure_type, self._format_failure_detail(
                api_name,
                failure_type,
                str(e) or None,
            )
            
        except requests.exceptions.RequestException as e:
            duration = time.time() - start_time
            self._update_api_stats(api_name, False, duration)
            
            # Check if it's a rate limiting or server error that should be retried
            error_str = str(e).lower()
            # (An error Response is falsy, so test it against None.)
            response = getattr(e, 'response', None)
            status_code = getattr(response, 'status_code', None) if response is not None else None
            
            explicit = getattr(e, 'failure_type', None)
            if explicit:
                failure_type = str(explicit)
                logger.debug(f"Enhanced Hybrid: {api_name} failed ({failure_type}) in {duration:.2f}s: {e}")
            elif (status_code == 429) or "429" in str(e) or "rate limit" in error_str:
                failure_type = 'throttled'
                self.api_stats[api_name]['throttled'] += 1
                logger.debug(f"Enhanced Hybrid: {api_name} rate limited in {duration:.2f}s: {e}")
            elif (status_code and status_code >= 500) or "500" in str(e) or "502" in str(e) or "503" in str(e) or "server error" in error_str or "service unavailable" in error_str:
                failure_type = 'server_error'
                logger.debug(f"Enhanced Hybrid: {api_name} server error in {duration:.2f}s: {e}")
            else:
                failure_type = 'other'
                logger.debug(f"Enhanced Hybrid: {api_name} failed in {duration:.2f}s: {e}")

            self._bump_stat(api_name, 'error')
            self._note_source_answer(api_name, STATE_FAILED, normalize_failure_reason(failure_type))
            failure_detail = str(e).strip()
            if status_code and str(status_code) not in failure_detail:
                failure_detail = f'HTTP {status_code}: {failure_detail}' if failure_detail else f'HTTP {status_code}'
            return None, [], None, False, failure_type, self._format_failure_detail(
                api_name,
                failure_type,
                failure_detail or None,
            )
            
        except Exception as e:
            duration = time.time() - start_time
            self._update_api_stats(api_name, False, duration)
            self._bump_stat(api_name, 'error')
            self._note_source_answer(api_name, STATE_FAILED, 'error')
            failure_type = 'other'
            logger.debug(f"Enhanced Hybrid: {api_name} failed in {duration:.2f}s: {e}")
            return None, [], None, False, failure_type, self._format_failure_detail(
                api_name,
                failure_type,
                str(e) or None,
            )
        finally:
            # Accumulate timing stats
            call_duration = time.time() - start_time
            with self._api_time_lock:
                self._api_total_time[api_name] = self._api_total_time.get(api_name, 0) + call_duration
                self._api_sem_wait_time[api_name] = self._api_sem_wait_time.get(api_name, 0) + sem_wait
            # Release per-API semaphore so other refs can use this API
            if sem is not None:
                sem.release()
    
    @staticmethod
    def _cited_doi(reference: Dict[str, Any]) -> Optional[str]:
        for key in ('doi', 'url', 'cited_url'):
            value = reference.get(key)
            if isinstance(value, str):
                doi = normalize_doi(value)
                if is_valid_doi_format(doi):
                    return doi
        return None

    def _is_cited_publication_match(
        self,
        verified_data: Optional[Dict[str, Any]],
        reference: Dict[str, Any],
    ) -> bool:
        doi = self._cited_doi(reference)
        if not doi or doi.startswith('10.48550/arxiv.') or not verified_data:
            return False
        matched_doi = verified_data.get('DOI') or verified_data.get('doi')
        return (
            verified_data.get('_matched_checker') == 'crossref'
            and isinstance(matched_doi, str)
            and normalize_doi(matched_doi) == doi
        )
    
    def _is_data_complete(self, verified_data: Dict[str, Any], reference: Dict[str, Any]) -> bool:
        """
        Check if the verified data is sufficiently complete for the reference verification
        
        Args:
            verified_data: Paper data returned by API
            reference: Original reference data
            
        Returns:
            True if data is complete enough to use, False if incomplete
        """
        if not verified_data:
            return False
        
        # If the reference has authors, the verified data should also have authors
        cited_authors = reference.get('authors', [])
        found_authors = verified_data.get('authors', [])
        
        # If we cited authors but found none, the data is incomplete
        if cited_authors and not found_authors:
            logger.debug(f"Enhanced Hybrid: Data incomplete - cited authors {cited_authors} but found none")
            return False
        
        return True
    
    def _merge_arxiv_with_semantic_scholar(
        self,
        arxiv_data: Dict[str, Any],
        arxiv_errors: List[Dict[str, Any]],
        arxiv_url: str,
        ss_data: Dict[str, Any],
        ss_errors: List[Dict[str, Any]],
        ss_url: str,
        reference: Dict[str, Any]
    ) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
        """
        Merge ArXiv verification results with Semantic Scholar data.
        
        Retain ArXiv's version-specific metadata. Semantic Scholar can supply
        a related index URL, but its publication DOI and venue may describe
        a different version of the work.
        
        Args:
            arxiv_data: Verified data from ArXiv
            arxiv_errors: Errors/warnings from ArXiv verification
            arxiv_url: ArXiv URL
            ss_data: Data from Semantic Scholar
            ss_errors: Errors from Semantic Scholar (used for venue checking)
            ss_url: Semantic Scholar URL
            reference: Original reference
            
        Returns:
            Tuple of (merged_data, merged_errors)
        """
        merged_data = dict(arxiv_data) if arxiv_data else {}
        merged_errors = list(arxiv_errors) if arxiv_errors else []
        
        if not ss_data:
            return merged_data, merged_errors
        
        # Add Semantic Scholar URL to external IDs
        if 'externalIds' not in merged_data:
            merged_data['externalIds'] = {}
        
        # Add S2 paper ID
        if ss_data.get('paperId'):
            merged_data['externalIds']['S2PaperId'] = ss_data['paperId']
        
        # Store Semantic Scholar URL
        merged_data['_semantic_scholar_url'] = ss_url
        
        return merged_data, merged_errors

    def _is_wrong_paper_match(self, reference, verified_data, errors, api_name):
        """Detect when a checker matched the WRONG paper.

        v0.7.63 fired on year-gap-≥5 + zero-author-overlap (Allen 2021 vs
        Zhang 2010). v0.7.67 broadens this with three additional signals
        for cases where the year is close enough to slip through:

          - SHORT cited title (≤3 tokens, e.g. "Osteoporosis", "Discoid
            meniscus") is a generic word/phrase that re-occurs across
            many papers. Treat zero-surname-overlap as wrong-paper even
            when the year gap is small.
          - Year-gap-≥2 + venue-mismatch + zero-overlap is also wrong-
            paper signature (Niu/Warindra discoid meniscus case: 2022
            Clin Sports Med vs 2024 Orthopaedic Proceedings).
          - Same-authors but the cited title is a SHORT generic phrase
            AND the actual title is far longer (length ratio ≥3) AND
            venue doesn't match → wrong paper. Catches the Ensrud 2017
            "Osteoporosis" review vs same-authors 2025 JAMA Netw Open
            "Identifying Younger Postmenopausal Women..." case.

        Always skipped when the match is DOI/ArXiv/PMID-anchored — those
        identifiers are authoritative and any drift is a real citation
        error worth surfacing.
        """
        if not verified_data:
            return False

        # DOI/ArXiv/PMID-anchored matches are authoritative; never reject.
        try:
            cited_doi = (reference.get('doi') or '').strip()
            if cited_doi:
                for prefix in ('https://doi.org/', 'http://doi.org/', 'doi:'):
                    if cited_doi.lower().startswith(prefix):
                        cited_doi = cited_doi[len(prefix):]
                        break
                vd_doi = (verified_data.get('doi') or '').strip()
                vd_ext = verified_data.get('externalIds') or {}
                vd_doi = vd_doi or vd_ext.get('DOI') or vd_ext.get('doi') or ''
                if vd_doi and cited_doi.lower() == str(vd_doi).strip().lower():
                    return False
            # ArXiv ID anchored?
            ref_url = (reference.get('url') or '') + ' ' + (reference.get('venue') or '')
            if 'arxiv.org' in ref_url.lower() or (reference.get('externalIds', {}) or {}).get('ArXiv'):
                return False
            # PMID anchored?
            cited_pmid = (
                reference.get('pmid')
                or (reference.get('externalIds') or {}).get('PubMed')
                or (reference.get('externalIds') or {}).get('PMID')
                or ''
            )
            cited_pmid = str(cited_pmid or '').strip()
            if cited_pmid:
                vd_ext = verified_data.get('externalIds') or {}
                vd_pmid = (
                    str(verified_data.get('pmid') or '').strip()
                    or str(vd_ext.get('PubMed') or '').strip()
                    or str(vd_ext.get('PMID') or '').strip()
                )
                if vd_pmid and cited_pmid == vd_pmid:
                    return False
        except Exception:
            pass

        # ── Year-gap calculation ──
        try:
            cited_year = int(reference.get('year')) if reference.get('year') else None
        except (TypeError, ValueError):
            cited_year = None
        actual_year = verified_data.get('year')
        try:
            actual_year = int(actual_year) if actual_year else None
        except (TypeError, ValueError):
            actual_year = None

        year_gap = None
        if cited_year and actual_year:
            year_gap = abs(cited_year - actual_year)
        else:
            for err in errors or []:
                etype = err.get('error_type') or err.get('warning_type') or ''
                if etype != 'year':
                    continue
                try:
                    correct_year = int(err.get('ref_year_correct') or 0)
                    cy = cited_year or int((err.get('cited_value') or '0') or 0)
                    if correct_year and cy:
                        year_gap = abs(correct_year - cy)
                        break
                except (TypeError, ValueError):
                    continue

        # ── Surname-overlap calculation ──
        try:
            from refchecker.utils.text_utils import normalize_diacritics_simple
        except Exception:
            normalize_diacritics_simple = lambda s: s  # noqa: E731

        def _surnames(names):
            out = set()
            for n in (names or []):
                if isinstance(n, dict):
                    n = n.get('name') or n.get('full_name') or ''
                if not n:
                    continue
                s = normalize_diacritics_simple(str(n).strip().lower())
                toks = [t for t in s.replace(',', ' ').split() if t]
                if not toks:
                    continue
                while toks and len(toks[-1].rstrip('.')) <= 3 and toks[-1].rstrip('.').isalpha():
                    if len(toks) == 1:
                        break
                    toks.pop()
                if toks:
                    for t in toks[-2:]:
                        # The 3-character floor filters Latin initials; names
                        # in other scripts (e.g. CJK) are routinely 1-2
                        # characters and must still count as surnames, or a
                        # record by entirely different authors looks like
                        # "overlap unknown" and is never rejected.
                        if len(t) >= 3 or not t.isascii():
                            out.add(t)
            return out

        cited_surnames = _surnames(reference.get('authors'))
        actual_surnames = _surnames(verified_data.get('authors') or [])
        if not cited_surnames or not actual_surnames:
            # Can't determine overlap; for the title+venue branch we may
            # still proceed below, but it requires title/venue mismatch.
            surname_overlap = None
        else:
            surname_overlap = len(cited_surnames & actual_surnames)

        # ── Title/venue helpers ──
        def _str(x):
            return str(x or '').strip()

        cited_title = _str(reference.get('title'))
        actual_title = _str(verified_data.get('title'))
        cited_title_tokens = len(cited_title.split())
        actual_title_tokens = len(actual_title.split())
        short_cited = 0 < cited_title_tokens <= 3
        if cited_title_tokens > 0 and actual_title_tokens > 0:
            length_ratio = max(cited_title_tokens, actual_title_tokens) / max(
                1, min(cited_title_tokens, actual_title_tokens)
            )
        else:
            length_ratio = 1.0
        title_length_mismatch = length_ratio >= 3.0

        venue_match = self._venues_compatible(
            reference.get('venue') or reference.get('journal') or '',
            verified_data.get('venue') or verified_data.get('journal') or '',
        )

        # ── Rules ──
        # Zero-author-overlap branch
        if surname_overlap == 0:
            if year_gap is not None and year_gap >= 5:
                logger.debug(
                    f"Enhanced Hybrid: wrong-paper on {api_name} — year_gap={year_gap}, "
                    f"zero author overlap"
                )
                return True
            if short_cited:
                logger.debug(
                    f"Enhanced Hybrid: wrong-paper on {api_name} — short cited title "
                    f"'{cited_title}' with zero author overlap"
                )
                return True
            if year_gap is not None and year_gap >= 2 and not venue_match:
                logger.debug(
                    f"Enhanced Hybrid: wrong-paper on {api_name} — year_gap={year_gap}, "
                    f"venue mismatch, zero author overlap"
                )
                return True

        # Title, first author and venue all disagree: the candidate shares
        # nothing that identifies the cited work.  A title below the
        # similarity threshold at which the checkers themselves report a
        # title error is not evidence of identity; with the cited first
        # author absent from the record and a different venue the record is
        # another work (a cited first author 'Zheng' against a paper by
        # 'Zhengdong Cai' in another journal).  Near-exact titles are kept:
        # a wrong author list on the right title is a real citation error.
        if self._title_author_and_venue_disagree(reference, verified_data):
            logger.debug(
                f"Enhanced Hybrid: wrong-paper on {api_name} — weak title match, "
                f"first author and venue both differ"
            )
            return True

        # Same-authors-but-generic-title branch (Ensrud "Osteoporosis"):
        # short cited title + wide title-length mismatch + venue mismatch
        # → wrong paper regardless of author overlap.
        if short_cited and title_length_mismatch and not venue_match:
            logger.debug(
                f"Enhanced Hybrid: wrong-paper on {api_name} — short generic cited title "
                f"'{cited_title}' ({cited_title_tokens} tok) vs much longer actual "
                f"({actual_title_tokens} tok), venue mismatch"
            )
            return True

        return False

    def _is_another_work(self, reference, verified_data, api_name) -> bool:
        """True for a record whose title is not the cited one and that nothing else ties to the citation.

        Sources that do not hold the cited work return another one by the same
        authors. It is kept for the near-miss note, not as the match.
        """
        from refchecker.utils.same_work import is_another_work, shares_an_author
        if api_name in ('arxiv_citation', 'openreview'):
            return False  # looked up by the cited id or link; a title search there needs 0.8 or more
        if not isinstance(verified_data, dict) or not is_another_work(reference, verified_data):
            return False
        logger.debug("Enhanced Hybrid: %s returned another work: %r", api_name, verified_data.get('title'))
        found = getattr(self._trace_local(), 'other_works', None)
        if found is not None and shares_an_author(reference, verified_data):
            found.append((self._format_api_name(api_name), verified_data))
        return True

    def _title_author_and_venue_disagree(self, reference, verified_data) -> bool:
        """True when a candidate record matches the cited work on none of
        title, first author and venue (see ``_is_wrong_paper_match``)."""
        from refchecker.config.settings import get_config
        from refchecker.utils.text_utils import (
            are_venues_substantially_different, compare_titles_with_latex_cleaning,
            enhanced_name_match, _is_et_al_author_token,
        )

        cited_title = str(reference.get('title') or '').strip()
        actual_title = str(verified_data.get('title') or '').strip()
        if not cited_title or not actual_title:
            return False
        threshold = get_config()['text_processing']['similarity_threshold']
        if compare_titles_with_latex_cleaning(cited_title, actual_title) >= threshold:
            return False

        cited_venue = _venue_text(reference.get('venue') or reference.get('journal'))
        actual_venue = _venue_text(verified_data.get('venue') or verified_data.get('journal'))
        if not cited_venue or not actual_venue:
            return False
        if self._venues_compatible(cited_venue, actual_venue) or not are_venues_substantially_different(
            cited_venue, actual_venue, paper_title=cited_title,
        ):
            return False

        cited_authors = [
            a for a in (reference.get('authors') or [])
            if isinstance(a, str) and a.strip() and not _is_et_al_author_token(a)
        ]
        actual_authors = []
        for author in verified_data.get('authors') or []:
            name = author.get('name') if isinstance(author, dict) else author
            if isinstance(name, str) and name.strip():
                actual_authors.append(name)
        if not cited_authors or not actual_authors:
            return False
        first = cited_authors[0]
        return not any(enhanced_name_match(first, name) for name in actual_authors)

    def _venues_compatible(self, cited_venue, actual_venue):
        """Cheap venue-equivalence check used by `_is_wrong_paper_match`.

        Tries (in order):
          1. Exact match after lowercase + punctuation strip
          2. Substring containment either direction
          3. `is_acceptable_abbreviation` from `venue_abbreviations`
             (handles NLM abbreviation ↔ full title pairs)

        Returns True when either string is empty (don't penalise missing
        venue data) and True on any positive signal. Conservative — when
        in doubt, return True (don't trigger wrong-paper rejection on a
        venue we simply can't classify).
        """
        cv = _venue_text(cited_venue)
        av = _venue_text(actual_venue)
        if not cv or not av:
            return True  # missing data — don't reject on venue signal

        def _norm(s):
            import re as _re
            s = s.lower()
            s = _re.sub(r'[\.,;:\(\)\[\]\"\'`]', ' ', s)
            s = _re.sub(r'\s+', ' ', s).strip()
            return s

        cv_n = _norm(cv)
        av_n = _norm(av)
        if not cv_n or not av_n:
            return True
        if cv_n == av_n:
            return True
        if cv_n in av_n or av_n in cv_n:
            return True

        try:
            from refchecker.utils.venue_abbreviations import is_acceptable_abbreviation
            if is_acceptable_abbreviation(cv, av) or is_acceptable_abbreviation(av, cv):
                return True
            from refchecker.utils.nlm_journals import same_nlm_journal
            if same_nlm_journal(cv, av):
                return True
        except Exception:
            pass
        return False

    def _has_major_author_discrepancy(self, errors):
        """Check if errors indicate a major author discrepancy.
        
        A major discrepancy means the DB entry's authors are completely
        different from the cited authors — suggesting a corrupt or wrong
        database entry (e.g., S2 duplicate with fabricated authors).
        
        Returns True only when there's zero overlap between cited and
        actual author last names, indicating the DB matched the wrong paper.
        """
        for error in errors:
            if error.get('error_type') != 'author':
                continue
            details = error.get('error_details', '')
            actual_str = error.get('ref_authors_correct', '')
            if not actual_str or not details:
                continue
            # Only flag if it says no authors matched at all.
            details_lower = details.lower()
            if 'no matching authors' in details_lower:
                logger.debug(
                    "Enhanced Hybrid: Major author discrepancy — no cited authors overlap with actual '%s'",
                    actual_str,
                )
                return True
            if 'not found in author list' not in details:
                continue
            # Extract cited author name from the error details
            # Format: "Author 1 mismatch\n       cited:  Name (not found...)\n       actual: ..."
            import re
            cited_match = re.search(r'cited:\s+(.+?)(?:\s+\(not found)', details)
            if not cited_match:
                continue
            cited_name = cited_match.group(1).strip().lower()
            actual_names = actual_str.lower()
            # Extract last names from cited author
            cited_parts = cited_name.split()
            # Check if ANY part of the cited name appears in actual authors
            has_overlap = False
            for part in cited_parts:
                if len(part) > 2 and part in actual_names:
                    has_overlap = True
                    break
            if not has_overlap:
                logger.debug(f"Enhanced Hybrid: Major author discrepancy — cited '{cited_name}' has no overlap with actual '{actual_str}'")
                return True
        return False

    @staticmethod
    def _has_identity_errors(errors) -> bool:
        """True when a match disputes WHO wrote or WHAT the cited work is.

        Author and title mismatches reported at error severity are the two
        findings that mark a reference as wrong (and feed the deterministic
        hallucination pre-screen).  Year/venue/URL notes do not count.
        """
        return any(
            (error.get('error_type') or '') in ('author', 'title')
            for error in errors or []
        )

    @staticmethod
    def _disputes_the_publication(reference, errors) -> bool:
        """True when the record names another venue, or a year more than one off."""
        for error in errors or []:
            kind = error.get('error_type') or error.get('warning_type')
            if kind == 'venue' and 'mismatch' in str(error.get('error_details') or error.get('warning_details') or '').lower():
                return True
            if kind == 'year':
                years = [re.match(r'\s*(\d{4})', str(value or '')) for value in (reference.get('year'), error.get('ref_year_correct'))]
                if all(years) and abs(int(years[0].group(1)) - int(years[1].group(1))) > 1:
                    return True
        return False

    def _is_identifier_anchored_match(self, reference, verified_data) -> bool:
        """True when the match was selected by an identifier the citation carries."""
        if not isinstance(verified_data, dict):
            return False
        ext = verified_data.get('externalIds') or {}
        cited_doi = self._cited_doi(reference)
        if cited_doi:
            matched = verified_data.get('doi') or verified_data.get('DOI') or ext.get('DOI') or ext.get('doi') or ''
            if matched and normalize_doi(str(matched)) == cited_doi:
                return True
        matched_arxiv = str(ext.get('ArXiv') or ext.get('arxiv') or '').lower()
        if matched_arxiv:
            cited_text = ' '.join(
                str(reference.get(key) or '')
                for key in ('url', 'cited_url', 'venue', 'journal', 'eprint', 'arxiv_id')
            ).lower()
            if matched_arxiv.split('v')[0] in cited_text:
                return True
        return False

    def _wants_second_opinion(self, reference, verified_data, errors) -> bool:
        """Should another source be consulted before this match is reported?

        A title-search match whose authors or title contradict the citation
        is as likely to be the wrong record (a duplicate or partial index
        entry, an erratum, a review, a reprint, an unrelated paper with the
        same title) as it is to be a wrong citation.  Before reporting the
        contradiction, the other sources are asked; a source that holds a
        record agreeing with the citation settles it.  Identifier-anchored
        matches are exempt: the citation itself selected that record.

        The same holds for a record of the right work with another venue or
        year: often a reprint, or a journal name misspelled in one index.
        """
        if not self._has_identity_errors(errors) and not self._disputes_the_publication(reference, errors):
            return False
        return not self._is_identifier_anchored_match(reference, verified_data)

    def _verify_arxiv_parallel(self, reference, failed_apis, attempted_apis):
        """Run ArXiv citation + Semantic Scholar API in parallel for ArXiv refs.
        
        ArXiv BibTeX is authoritative for the cited preprint's metadata.
        S2 API supplies a related index link without replacing its version.
        
        Returns result tuple or None if both failed.
        """
        logger.debug("Enhanced Hybrid: ArXiv reference — running ArXiv citation + Semantic Scholar in parallel")
        
        futures = {}
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="HybridAPI") as pool:
            if self.arxiv_citation:
                self._append_attempted_api(attempted_apis, 'arxiv_citation')
                futures['arxiv_citation'] = pool.submit(
                    self._bind_trace(self._try_api), 'arxiv_citation', self.arxiv_citation, reference)
            if self.semantic_scholar:
                self._append_attempted_api(attempted_apis, 'semantic_scholar')
                # Semantic Scholar only adds an index link to an arXiv match,
                # so it does not wait out a 429 pause here (see below).
                futures['semantic_scholar'] = pool.submit(
                    self._bind_trace(self._try_s2_yielding), reference)
        
        arxiv_result = None
        ss_result = None
        ss_paused = False
        
        for name, future in futures.items():
            verified_data, errors, url, success, failure_type, failure_detail = future.result()
            if name == 'semantic_scholar' and failure_type == FAILURE_PAUSED:
                ss_paused = True
                continue
            if name == 'arxiv_citation':
                if success:
                    arxiv_result = (verified_data, errors, url)
                elif failure_type not in ('none', 'not_found'):
                    failed_apis.append({
                        'name': 'arxiv_citation',
                        'instance': self.arxiv_citation,
                        'failure_type': failure_type,
                        'failure_detail': failure_detail,
                        'active': True,
                    })
            elif name == 'semantic_scholar':
                if success:
                    ss_result = (verified_data, errors, url)
                elif failure_type not in ('none', 'not_found'):
                    failed_apis.append({
                        'name': 'semantic_scholar',
                        'instance': self.semantic_scholar,
                        'failure_type': failure_type,
                        'failure_detail': failure_detail,
                        'active': True,
                    })
        
        if ss_paused and not arxiv_result:
            # ArXiv did not verify it: Semantic Scholar may decide, so ask it
            # now and wait for the pause like any unverified lookup.
            verified_data, errors, url, success, failure_type, failure_detail = self._try_api(
                'semantic_scholar', self.semantic_scholar, reference)
            if success:
                ss_result = (verified_data, errors, url)
            elif failure_type not in ('none', 'not_found'):
                failed_apis.append({
                    'name': 'semantic_scholar',
                    'instance': self.semantic_scholar,
                    'failure_type': failure_type,
                    'failure_detail': failure_detail,
                    'active': True,
                })

        # Merge results
        if arxiv_result and ss_result:
            ss_data, ss_errors, ss_url = ss_result
            if ss_data:
                ss_venue = self.semantic_scholar.get_venue_from_paper_data(ss_data)
                if ss_venue and 'arxiv' in ss_venue.lower():
                    logger.debug("Enhanced Hybrid: Semantic Scholar only found ArXiv venue, skipping merge")
                    return arxiv_result
            arxiv_data, arxiv_errors, arxiv_url = arxiv_result
            merged_data, merged_errors = self._merge_arxiv_with_semantic_scholar(
                arxiv_data, arxiv_errors, arxiv_url,
                ss_data, ss_errors, ss_url,
                reference)
            return merged_data, merged_errors, arxiv_url
        
        if arxiv_result:
            return arxiv_result
        if ss_result:
            return ss_result
        return None

    def _handle_arxiv_result(self, result, reference):
        """Return an ArXiv verification result, short-circuiting wrong IDs.

        The ArXiv citation checker is authoritative for an explicit cited
        ArXiv ID.  A title error with very low similarity means that ID points
        at a different paper, so do not let a later title search against a
        database mask the bad cited URL.
        """
        verified_data, errors, url = result

        has_title_error = any(
            e.get('error_type') == 'title' for e in (errors or [])
        )
        if has_title_error:
            cited_title = reference.get('title', 'unknown')
            actual_title = (verified_data or {}).get('title', 'unknown')
            # Compute similarity to distinguish "completely different paper"
            # from "same paper, revised title between versions". Truly
            # different papers score 0.0-0.1; revised titles score higher.
            from refchecker.utils.text_utils import compare_titles_with_latex_cleaning
            title_sim = compare_titles_with_latex_cleaning(cited_title, actual_title)
            if title_sim < 0.25:
                arxiv_url = reference.get('cited_url') or reference.get('url', '') or url
                logger.debug(
                    f"Enhanced Hybrid: ArXiv URL points to a different paper "
                    f"(cited: '{cited_title}', actual: '{actual_title}', "
                    f"sim={title_sim:.2f}) — returning as unverified"
                )
                return None, [
                    {
                        'error_type': 'unverified',
                        'error_details': f'Could not verify: {cited_title}',
                    },
                    {
                        'error_type': 'url',
                        'error_details': f'Cited URL does not reference this paper: {arxiv_url}',
                    },
                ], arxiv_url

            logger.debug(
                f"Enhanced Hybrid: ArXiv title mismatch but titles "
                f"are similar (sim={title_sim:.2f}), treating as "
                f"version update: '{cited_title}' vs '{actual_title}'"
            )

        return result

    def _verify_non_arxiv_parallel(self, reference, failed_apis, attempted_apis, skip_ss: bool = False):
        """Try Semantic Scholar first (highest hit rate), then fallback APIs in parallel.
        
        Returns (result, incomplete_results) where result is a complete
        (verified_data, errors, url) tuple or None, and incomplete_results
        is a dict of {'crossref': ..., 'openalex': ...} for Phase 3 fallback.
        incomplete_results are kept as local variables to avoid thread-safety
        issues when multiple threads share the same checker instance.
        """
        last_crossref_result = None
        last_openalex_result = None
        # First complete match that contradicts the cited authors/title; it is
        # reported only if no other source holds a record that agrees.
        disputed_result = None

        # Try Semantic Scholar first — it succeeds ~92% of the time.
        # Skip SS when the local DB (233M papers) already returned not_found:
        # if it's not in the DB, it's almost certainly not on the SS API either,
        # and the API call just wastes time and rate-limit budget.
        #
        # While Semantic Scholar is paused after a 429 the lookup does not
        # wait: the other sources are asked first, and Semantic Scholar is
        # asked again (waiting this time) only if none of them verified the
        # reference. A worker never sleeps in a Semantic Scholar pause while
        # Crossref, OpenAlex or PubMed could answer for its reference.
        ss_deferred = False

        def take_ss_answer(verified_data, errors, url, success, failure_type, failure_detail):
            if success:
                if self._is_data_complete(verified_data, reference):
                    if not self._wants_second_opinion(reference, verified_data, errors):
                        return 'match', (verified_data, errors, url)
                    logger.debug(
                        "Enhanced Hybrid: semantic_scholar match disputes the cited authors/title "
                        "without an identifier anchor; asking the other sources before reporting it"
                    )
                    return 'disputed', (verified_data, errors, url)
            elif failure_type not in ('none', 'not_found'):
                failed_apis.append({
                    'name': 'semantic_scholar',
                    'instance': self.semantic_scholar,
                    'failure_type': failure_type,
                    'failure_detail': failure_detail,
                    'active': True,
                })
            return None

        if self.semantic_scholar and not skip_ss:
            self._append_attempted_api(attempted_apis, 'semantic_scholar')
            ss_answer = self._try_s2_yielding(reference)
            if ss_answer[4] == FAILURE_PAUSED:
                ss_deferred = True
                logger.debug("Enhanced Hybrid: Semantic Scholar is paused after a 429; asking the other sources first")
            else:
                taken = take_ss_answer(*ss_answer)
                if taken is not None and taken[0] == 'disputed':
                    disputed_result = taken[1]
                elif taken is not None:
                    return taken[1], {}
        elif self.semantic_scholar and skip_ss:
            # The complete local Semantic Scholar snapshot already answered.
            self._note_source_answer('semantic_scholar', STATE_SKIPPED, 'local_s2_answered')

        # SS failed or incomplete — fire remaining APIs in parallel
        fallback_apis = []
        if self.crossref and 'crossref' not in attempted_apis:
            fallback_apis.append(('crossref', self.crossref))
        if self.openalex:
            fallback_apis.append(('openalex', self.openalex))
        if self.dblp:
            fallback_apis.append(('dblp', self.dblp))
        if self.acl_anthology:
            fallback_apis.append(('acl_anthology', self.acl_anthology))
        # PubMed joins the parallel round for references that look like
        # medical literature; any other reference reaches it as a last resort
        # in _verify_reference_core before it is reported unverified.
        if getattr(self, 'pubmed', None) and self._wants_pubmed_early(reference):
            fallback_apis.append(('pubmed', self.pubmed))
        # Paperclip runs at the END of the priority list — it's a
        # secondary/biomedical-fallback signal, not a primary metadata
        # source. Only opted-in users (PAPERCLIP_API_KEY set + SDK
        # installed) ever hit this.
        if self.paperclip:
            fallback_apis.append(('paperclip', self.paperclip))

        if fallback_apis:
            logger.debug(f"Enhanced Hybrid: SS failed, launching {len(fallback_apis)} fallback APIs in parallel")
            futures = {}
            with ThreadPoolExecutor(max_workers=len(fallback_apis), thread_name_prefix="HybridAPI") as pool:
                for api_name, api_instance in fallback_apis:
                    self._append_attempted_api(attempted_apis, api_name)
                    futures[api_name] = pool.submit(
                        self._bind_trace(self._try_api), api_name, api_instance, reference)

            priority = ['crossref', 'openalex', 'pubmed', 'dblp', 'acl_anthology', 'paperclip']
            for api_name in priority:
                if api_name not in futures:
                    continue
                verified_data, errors, url, success, failure_type, failure_detail = futures[api_name].result()
                if not success and failure_type not in ('none', 'not_found'):
                    api_inst = dict(fallback_apis)[api_name]
                    failed_apis.append({
                        'name': api_name,
                        'instance': api_inst,
                        'failure_type': failure_type,
                        'failure_detail': failure_detail,
                        'active': True,
                    })
                if success:
                    if self._is_data_complete(verified_data, reference):
                        if not self._wants_second_opinion(reference, verified_data, errors):
                            if disputed_result is not None:
                                logger.debug(
                                    f"Enhanced Hybrid: {api_name} holds a record that agrees with the "
                                    "citation; using it instead of the disputed match"
                                )
                            return (verified_data, errors, url), {}
                        if disputed_result is None:
                            disputed_result = (verified_data, errors, url)
                        continue
                    if api_name == 'crossref':
                        last_crossref_result = (verified_data, errors, url)
                    elif api_name == 'openalex':
                        last_openalex_result = (verified_data, errors, url)

        if ss_deferred:
            # No other source verified the reference: Semantic Scholar may
            # decide it, so ask it now and wait out the pause. Its answer
            # takes the place it has when it is asked first.
            taken = take_ss_answer(*self._try_api('semantic_scholar', self.semantic_scholar, reference))
            if taken is not None and taken[0] == 'disputed':
                # Asked first, its disputed record would have been the first.
                disputed_result = taken[1]
            elif taken is not None:
                return taken[1], {}

        if disputed_result is not None:
            # Every source that has the work disputes the citation (or no other
            # source has it): report the first finding, as before.
            return disputed_result, {}

        arxiv_title_result = self._try_arxiv_title_search(reference, attempted_apis)
        if arxiv_title_result is not None:
            return arxiv_title_result, {}
        
        # Try OpenReview as a secondary step (not parallelized — rare path)
        if self.openreview:
            if hasattr(self.openreview, 'is_openreview_reference') and self.openreview.is_openreview_reference(reference):
                self._append_attempted_api(attempted_apis, 'openreview')
                verified_data, errors, url, success, failure_type, failure_detail = self._try_api('openreview', self.openreview, reference)
                if success:
                    return (verified_data, errors, url), {}
                if failure_type not in ('none', 'not_found'):
                    failed_apis.append({
                        'name': 'openreview',
                        'instance': self.openreview,
                        'failure_type': failure_type,
                        'failure_detail': failure_detail,
                        'active': True,
                    })
            elif hasattr(self.openreview, 'verify_reference_by_search'):
                venue = reference.get('venue', reference.get('journal', '')).lower()
                openreview_venues = ['iclr', 'icml', 'neurips', 'nips', 'aaai', 'ijcai',
                    'international conference on learning representations',
                    'international conference on machine learning',
                    'neural information processing systems']
                if any(v in venue for v in openreview_venues):
                    self._append_attempted_api(attempted_apis, 'openreview')
                    verified_data, errors, url, success, failure_type, failure_detail = self._try_openreview_search(reference)
                    if success:
                        self._note_source_answer('openreview', STATE_FOUND)
                    elif failure_type == 'not_found':
                        self._note_source_answer('openreview', STATE_NEGATIVE)
                    elif failure_type != 'none':
                        self._note_source_answer('openreview', STATE_FAILED, normalize_failure_reason(failure_type))
                    if success:
                        return (verified_data, errors, url), {}
                    if failure_type not in ('none', 'not_found'):
                        failed_apis.append({
                            'name': 'openreview',
                            'instance': self.openreview,
                            'failure_type': failure_type,
                            'failure_detail': failure_detail,
                            'active': True,
                        })
        
        # Return None with any incomplete results for Phase 3 fallback
        incomplete = {}
        if last_crossref_result:
            incomplete['crossref'] = last_crossref_result
        if last_openalex_result:
            incomplete['openalex'] = last_openalex_result
        return None, incomplete

    def _try_arxiv_title_search(self, reference, attempted_apis):
        """Try ArXiv title search for non-ArXiv citations before loose venue fallbacks."""
        if not self.arxiv_citation or not hasattr(self.arxiv_citation, 'find_arxiv_id_by_title'):
            return None

        title = reference.get('title', '').strip()
        if not title:
            return None

        try:
            arxiv_id, _ = self.arxiv_citation.extract_arxiv_id(reference)
        except Exception:
            arxiv_id = None
        if arxiv_id:
            return None

        try:
            arxiv_id = self.arxiv_citation.find_arxiv_id_by_title(
                title,
                authors=reference.get('authors', []),
                year=reference.get('year'),
            )
        except Exception as exc:
            logger.debug("Enhanced Hybrid: ArXiv title search failed: %s", exc)
            return None

        if not arxiv_id:
            return None

        arxiv_reference = dict(reference)
        arxiv_reference['url'] = f'https://arxiv.org/abs/{arxiv_id}'
        self._append_attempted_api(attempted_apis, 'arxiv_citation')
        verified_data, errors, url, success, _failure_type, _failure_detail = self._try_api(
            'arxiv_citation',
            self.arxiv_citation,
            arxiv_reference,
        )
        if success and verified_data is not None:
            logger.debug("Enhanced Hybrid: ArXiv title search verification succeeded for %s", arxiv_id)
            return verified_data, errors, url
        return None

    # ------------------------------------------------------------------
    # Post-verification checks (shared by CLI, WebUI, and bulk paths)
    # ------------------------------------------------------------------

    def _extract_verified_arxiv_id(
        self,
        reference: Dict[str, Any],
        verified_data: Optional[Dict[str, Any]],
        url: Optional[str],
    ) -> Optional[str]:
        """Return the best ArXiv ID available from reference or verified data."""
        from refchecker.utils.url_utils import extract_arxiv_id_from_url

        for candidate in (
            reference.get('url'),
            reference.get('cited_url'),
            reference.get('venue'),
            url,
        ):
            arxiv_id = extract_arxiv_id_from_url(candidate or '')
            if arxiv_id:
                return arxiv_id

        if verified_data:
            ext = verified_data.get('externalIds') or {}
            arxiv_id = ext.get('ArXiv') or ext.get('arxiv')
            if arxiv_id:
                return str(arxiv_id)

        return None

    def _apply_arxiv_version_warnings(
        self,
        verified_data: Optional[Dict[str, Any]],
        errors: List[Dict[str, Any]],
        url: Optional[str],
        reference: Dict[str, Any],
    ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Convert version-only ArXiv metadata mismatches to warnings.

        This normalizes the result at the shared checker layer so CLI, bulk,
        and WebUI all see the same warning-only record before any presentation
        or hallucination code runs.
        """
        if not self.arxiv_citation or not errors:
            return verified_data, errors, url
        if any(e.get('warning_type') and 'update' in e.get('warning_type', '').lower() for e in errors):
            return verified_data, errors, url

        arxiv_id = self._extract_verified_arxiv_id(reference, verified_data, url)
        if not arxiv_id:
            return verified_data, errors, url

        try:
            arxiv_ref = dict(reference)
            arxiv_ref['url'] = f'https://arxiv.org/abs/{arxiv_id}'
            arxiv_data, arxiv_errors, arxiv_url = self.arxiv_citation.verify_reference(arxiv_ref)
        except Exception as exc:
            logger.debug("Enhanced Hybrid: shared ArXiv version check failed: %s", exc)
            return verified_data, errors, url

        if not arxiv_data or not arxiv_errors:
            return verified_data, errors, url

        has_version_warning = any(
            e.get('warning_type') and 'update' in e.get('warning_type', '').lower()
            for e in arxiv_errors
        )
        has_real_error = any(e.get('error_type') for e in arxiv_errors)
        if not has_version_warning or has_real_error:
            return verified_data, errors, url

        annotated_data = self._annotate_match_source(
            arxiv_data,
            'arxiv_citation',
            self.arxiv_citation,
        )
        logger.debug(
            "Enhanced Hybrid: ArXiv version update converted errors to warnings for %s",
            arxiv_id,
        )
        return annotated_data, arxiv_errors, arxiv_url or url

    def _check_arxiv_id_mismatch(self, reference: Dict[str, Any],
                                  verified_data: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Check if the cited ArXiv ID actually points to the cited paper.

        Returns a list of errors (arxiv_id or title type) if there's a
        mismatch, or an empty list if the ID is correct or absent.
        """
        from refchecker.utils.url_utils import extract_arxiv_id_from_url
        from refchecker.utils.text_utils import calculate_title_similarity, compare_authors

        ref_arxiv_id = None
        if reference.get('url') and 'arxiv.org/abs/' in reference['url']:
            ref_arxiv_id = extract_arxiv_id_from_url(reference['url'])
        if not ref_arxiv_id and reference.get('venue'):
            ref_arxiv_id = extract_arxiv_id_from_url(reference['venue'])
        if not ref_arxiv_id:
            return []

        # Look up what the ArXiv ID actually points to
        actual_paper = None
        if self.arxiv_citation:
            try:
                actual_data, _, _ = self.arxiv_citation.verify_reference(
                    {'url': f'https://arxiv.org/abs/{ref_arxiv_id}',
                     'title': '', 'authors': [], 'raw_text': ''}
                )
                if actual_data:
                    actual_paper = actual_data
            except Exception:
                pass

        # Check verified_data for ArXiv ID mismatch
        if verified_data:
            ext = verified_data.get('externalIds', {})
            correct_id = ext.get('ArXiv') or ext.get('arxiv')
            if correct_id and ref_arxiv_id != correct_id:
                return [{'error_type': 'arxiv_id',
                         'error_details': f"Incorrect ArXiv ID: ArXiv ID {ref_arxiv_id} should be {correct_id}"}]

        if not actual_paper:
            return []

        expected_title = reference.get('title', '').strip()
        if not expected_title:
            return []

        actual_title = actual_paper.get('title', '')
        title_sim = calculate_title_similarity(expected_title.lower(), actual_title.lower())

        if title_sim < 0.4:
            # Titles very different — check authors to distinguish wrong ID vs inaccurate title
            expected_authors = reference.get('authors', [])
            actual_authors_raw = actual_paper.get('authors', [])
            actual_author_names = [
                a.get('name', str(a)) if isinstance(a, dict) else str(a)
                for a in actual_authors_raw
            ]
            authors_match = False
            if expected_authors and actual_author_names:
                try:
                    authors_match, _ = compare_authors(expected_authors, actual_author_names)
                except Exception:
                    pass
            if authors_match:
                return [{'error_type': 'title',
                         'error_details': f"Inaccurate title: cited as '{expected_title}' but ArXiv paper is titled '{actual_title}'"}]
            else:
                return [{'error_type': 'arxiv_id',
                         'error_details': f"Incorrect ArXiv ID: ArXiv ID {ref_arxiv_id} points to '{actual_title}'"}]
        return []

    def _try_arxiv_re_verify(self, errors: List[Dict[str, Any]],
                              verified_data: Optional[Dict[str, Any]],
                              reference: Dict[str, Any]) -> Optional[Tuple]:
        """Re-verify against ArXiv when the DB likely matched the wrong paper.

        Triggers when there's an author error with ≤10% overlap (catastrophic
        mismatch). Returns (errors, url, verified_data) on success, or None.
        """
        author_err = next(
            (e for e in errors if (e.get('error_type') or '').lower() == 'author'),
            None,
        )
        if author_err is None:
            return None

        cited_authors = author_err.get('ref_authors_cited', '')
        correct_authors = author_err.get('ref_authors_correct', '')
        if not cited_authors:
            ref_authors = reference.get('authors', [])
            cited_authors = ', '.join(
                a.get('name', a) if isinstance(a, dict) else str(a)
                for a in ref_authors
            ) if isinstance(ref_authors, list) else str(ref_authors)
        if not cited_authors or not correct_authors:
            return None

        from refchecker.core.hallucination_policy import _compute_author_overlap
        overlap = _compute_author_overlap(cited_authors, correct_authors)

        # Trigger re-verification when:
        # 1. Catastrophic mismatch (≤10% overlap — wrong paper matched), OR
        # 2. Cited has slightly MORE authors than the DB entry (1-2 extra)
        #    AND high overlap — S2/DB may have incomplete author data while
        #    ArXiv has the complete list.  Don't trigger for large differences
        #    (≥3 extra) as those indicate fabricated author lists.
        # 3. DB/S2 has MORE authors than cited AND high overlap — likely an
        #    ArXiv version update where authors were added in a newer version.
        #    The ArXiv version checker can match the cited authors to a
        #    historical version and convert the error to a warning.
        # 4. High overlap but first author differs — likely an author
        #    reordering between ArXiv versions (e.g. preprint vs published).
        cited_count = len([a for a in cited_authors.split(',') if a.strip()])
        correct_count = len([a for a in correct_authors.split(',') if a.strip()])
        cited_more = 0 < (cited_count - correct_count) <= 2
        correct_more = 0 < (correct_count - cited_count)

        # Check for first-author order change with high overall overlap
        first_author_differs = False
        if overlap is not None and overlap >= 0.8 and cited_count == correct_count:
            cited_first = cited_authors.split(',')[0].strip().lower() if cited_authors else ''
            correct_first = correct_authors.split(',')[0].strip().lower() if correct_authors else ''
            if cited_first and correct_first and cited_first != correct_first:
                first_author_differs = True

        if overlap is not None and overlap <= 0.1:
            logger.debug(
                "DB match has catastrophic author mismatch (%.0f%% overlap) — "
                "attempting ArXiv re-verification for '%s'",
                overlap * 100, reference.get('title', '')[:60],
            )
        elif cited_more and overlap is not None and overlap >= 0.5:
            logger.debug(
                "DB has fewer authors (%d) than cited (%d), overlap %.0f%% — "
                "attempting ArXiv re-verification for '%s'",
                correct_count, cited_count, overlap * 100,
                reference.get('title', '')[:60],
            )
        elif correct_more and overlap is not None and overlap >= 0.5:
            logger.debug(
                "DB has more authors (%d) than cited (%d), overlap %.0f%% — "
                "likely ArXiv version update, attempting ArXiv re-verification for '%s'",
                correct_count, cited_count, overlap * 100,
                reference.get('title', '')[:60],
            )
        elif first_author_differs:
            logger.debug(
                "First-author order change with %.0f%% overlap — "
                "attempting ArXiv re-verification for '%s'",
                overlap * 100, reference.get('title', '')[:60],
            )
        else:
            return None

        if not self.arxiv_citation:
            return None

        arxiv_id = None
        try:
            arxiv_id, _ = self.arxiv_citation.extract_arxiv_id(reference)
        except Exception:
            pass
        if not arxiv_id and verified_data:
            ext = verified_data.get('externalIds') or {}
            arxiv_id = ext.get('ArXiv') or ext.get('arxiv') or None

        if not arxiv_id:
            return None

        try:
            # Ensure the reference has an ArXiv URL for the citation checker
            re_ref = dict(reference)
            if not re_ref.get('url') or 'arxiv.org' not in re_ref.get('url', ''):
                re_ref['url'] = f'https://arxiv.org/abs/{arxiv_id}'
            arxiv_data, arxiv_errors, arxiv_url = self.arxiv_citation.verify_reference(re_ref)
            if arxiv_data is not None:
                arxiv_data = self._annotate_match_source(
                    arxiv_data,
                    'arxiv_citation',
                    self.arxiv_citation,
                )
                logger.debug("ArXiv re-verification succeeded for %s", arxiv_id)
                return arxiv_errors or [], arxiv_url, arxiv_data
        except Exception as exc:
            logger.debug("ArXiv re-verification failed: %s", exc)

        return None

    def _postprocess_verification(
        self,
        verified_data: Optional[Dict[str, Any]],
        errors: List[Dict[str, Any]],
        url: Optional[str],
        reference: Dict[str, Any],
    ) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Apply post-verification checks shared by all code paths.

        1. ArXiv re-verification for catastrophic author mismatches
        2. Independent ArXiv ID mismatch check
        3. Error formatting

        Called at the end of verify_reference() so CLI, WebUI, and bulk
        all get identical results.
        """
        # An accessible preprint must not replace the cited publication.
        publication_match = self._is_cited_publication_match(
            verified_data, reference,
        )

        # 1. ArXiv re-verify when the DB matched the wrong paper
        if errors and verified_data is not None and not publication_match:
            re_result = self._try_arxiv_re_verify(errors, verified_data, reference)
            if re_result is not None:
                errors, url, verified_data = re_result

        # 2. Convert ArXiv version-only metadata differences to warnings.
        if errors and verified_data is not None and not publication_match:
            verified_data, errors, url = self._apply_arxiv_version_warnings(
                verified_data, errors, url, reference,
            )

        # 3. Independent ArXiv ID check — skip when the hybrid checker
        #    already verified the paper with no errors (avoids false
        #    positives from paraphrased titles in the S2 API).
        #    Also skip when version checking already converted title errors
        #    to warnings (e.g., "title (v9 vs v10 update)") — the version
        #    checker has already handled the title discrepancy.
        if errors:  # only when there are existing errors
            already_has_arxiv = any(e.get('error_type') == 'arxiv_id' for e in errors)
            has_version_title_warning = any(
                'title' in (e.get('warning_type') or '').lower()
                and 'update' in (e.get('warning_type') or '').lower()
                for e in errors
            )
            if not already_has_arxiv and not has_version_title_warning:
                arxiv_errors = self._check_arxiv_id_mismatch(reference, verified_data)
                if arxiv_errors:
                    errors = (errors or []) + arxiv_errors

        return verified_data, errors or [], url

    @staticmethod
    def _record_dois(verified_data: Dict[str, Any]) -> List[str]:
        """Every DOI the matched record is known by, normalised."""
        values = [verified_data.get('DOI'), verified_data.get('doi')]
        external_ids = verified_data.get('externalIds')
        if isinstance(external_ids, dict):
            values.append(external_ids.get('DOI'))
        dois = []
        for value in values:
            if isinstance(value, str) and value.strip():
                dois.append(normalize_doi(value))
        return dois

    def _add_cited_doi_identity_error(
        self,
        verified_data: Optional[Dict[str, Any]],
        errors: Optional[List[Dict[str, Any]]],
        reference: Dict[str, Any],
    ) -> None:
        """Report a cited DOI that names another work or does not exist.

        Two cases the per-source DOI comparison cannot see:

        * the record was fetched *by* the cited DOI and neither its title
          nor its authors are the cited ones -- the DOI belongs to a different
          work, which is an identifier problem and not merely a title/author
          discrepancy;
        * the record was found by title in a source that carries no DOI for
          it (arXiv, DBLP, ...), so a made-up DOI went unchecked. Only a
          definitive "no such DOI" from doi.org is reported; a failed lookup
          says nothing.

        Appends to ``errors`` in place. ArXiv DOIs are left to the arXiv-ID
        checks.
        """
        if not isinstance(verified_data, dict) or errors is None:
            return
        cited_doi = self._cited_doi(reference)
        if not cited_doi or cited_doi.startswith('10.48550/arxiv.'):
            return
        for entry in errors:
            if (entry.get('error_type') in ('doi', 'unverified', 'api_failure')
                    or entry.get('warning_type') == 'doi'):
                return

        record_dois = self._record_dois(verified_data)
        if cited_doi in record_dois:
            has_title_error = any(e.get('error_type') == 'title' for e in errors)
            matched_title = verified_data.get('title') or ''
            if isinstance(matched_title, list):
                matched_title = matched_title[0] if matched_title else ''
            # A different work has a different title *and* different authors.
            # A typo in the title, a translated title or a retitled version
            # keeps the authors, and is the title check's business.
            has_author_error = any(
                (e.get('error_type') or '').startswith('author') for e in errors
            )
            title_sim = 1.0
            if has_title_error and has_author_error and matched_title:
                from refchecker.utils.text_utils import compare_titles_with_latex_cleaning
                title_sim = compare_titles_with_latex_cleaning(
                    reference.get('title') or '', matched_title,
                )
            if title_sim < 0.25:
                errors.append({
                    'error_type': 'doi',
                    'error_details': (
                        f"Cited DOI {cited_doi} belongs to a different work: "
                        f"'{matched_title}'"
                    ),
                })
            return

        from refchecker.utils import doi_utils
        if doi_utils.doi_is_unregistered(cited_doi):
            error = {
                'error_type': 'doi',
                'error_details': f"Cited DOI {cited_doi} does not exist (not registered at doi.org)",
            }
            if record_dois:
                error['ref_doi_correct'] = record_dois[0]
            errors.append(error)

    @staticmethod
    def _add_title_wording_warning(
        verified_data: Optional[Dict[str, Any]],
        errors: Optional[List[Dict[str, Any]]],
        reference: Dict[str, Any],
    ) -> None:
        """Warn when the matched title replaces a word of the cited title.

        Appends to ``errors`` in place. Silent when a title error or warning
        is already present, or when nothing was matched.
        """
        if not isinstance(verified_data, dict) or errors is None:
            return
        if any(entry.get('info_type') == 'matched_by_locator' or entry.get('warning_type') == 'possible_deposit_merge'
               for entry in errors):
            return  # the titles are known to differ, and the finding says so
        # A title read from the DOI record is compared as the citation wrote it.
        cited_title = reference.get('title_citation_text') or reference.get('title') or ''
        matched_title = verified_data.get('title') or ''
        if isinstance(matched_title, list):
            matched_title = matched_title[0] if matched_title else ''
        if not cited_title or not isinstance(matched_title, str) or not matched_title:
            return
        for entry in errors:
            if (entry.get('error_type') in ('title', 'unverified', 'api_failure')
                    or entry.get('warning_type') == 'title'):
                return
        from refchecker.utils.text_utils import find_title_word_substitutions, strip_latex_commands
        cited_clean = strip_latex_commands(cited_title)
        substitutions = find_title_word_substitutions(cited_clean, matched_title)
        if not substitutions:
            return
        from refchecker.utils.error_utils import format_title_mismatch
        changed = '; '.join(f"'{a}' vs '{b}'" for a, b in substitutions)
        errors.append({
            'warning_type': 'title',
            'warning_details': format_title_mismatch(cited_clean, matched_title)
            + f" (wording differs: {changed})",
            'ref_title_correct': matched_title,
        })

    def would_repair_title(self, reference: Dict[str, Any], record: Dict[str, Any]) -> bool:
        """True when *record*, found by the cited DOI, supplies a title the parse got wrong."""
        from refchecker.utils.doi_title_repair import clean_record_title, find_title_repair
        from refchecker.utils.text_utils import compare_titles_with_latex_cleaning
        doi = self._cited_doi(reference)
        if not doi or doi.startswith('10.48550/arxiv.') or doi not in self._record_dois(record):
            return False
        title = str(reference.get('title') or '')
        if title and compare_titles_with_latex_cleaning(title, clean_record_title(record.get('title'))) >= 0.8:
            return False
        return find_title_repair(reference, record) is not None

    def _repair_title_from_doi(self, reference, verified_data, errors) -> List[Dict[str, Any]]:
        """Read a badly parsed title from the record of the cited DOI.

        See :mod:`refchecker.utils.doi_title_repair` for the conditions. Only
        the title finding is dropped. Authors and journal are compared again
        when the citation text around the title gives them; every other
        finding stays.
        """
        errors = list(errors or [])
        if not isinstance(verified_data, dict) or any(e.get('error_type') == 'unverified' for e in errors):
            return errors
        has_title_finding = any('title' in (e.get('error_type'), e.get('warning_type')) for e in errors)
        if (reference.get('title') and not has_title_finding) or not self.would_repair_title(reference, verified_data):
            return errors
        from refchecker.utils.doi_title_repair import find_title_repair, repair_note, repair_updates, wording_differences
        from refchecker.utils.error_utils import create_venue_warning, format_title_mismatch
        from refchecker.utils.text_utils import are_venues_substantially_different, compare_authors
        updates = repair_updates(
            reference, verified_data, find_title_repair(reference, verified_data), self._cited_doi(reference),
            authors_disputed=any((e.get('error_type') or '').startswith('author') for e in errors),
        )
        kept = [e for e in errors if 'title' not in (e.get('error_type'), e.get('warning_type'))]
        record_authors = [a if isinstance(a, dict) else {'name': str(a)} for a in verified_data.get('authors') or []]
        record_authors = [a for a in record_authors if a.get('name')]
        if 'authors' in updates and record_authors:
            kept = [e for e in kept if not (e.get('error_type') or '').startswith('author')]
            matches, message = compare_authors(updates['authors'], record_authors)
            if not matches:
                kept.append({
                    'error_type': 'author', 'error_details': message,
                    'ref_authors_correct': ', '.join(a['name'] for a in record_authors),
                })
        if 'venue' in updates:
            kept = [e for e in kept if 'venue' not in (e.get('error_type'), e.get('warning_type'))]
            record_venue = _venue_text(verified_data.get('venue') or verified_data.get('journal'))
            if record_venue and are_venues_substantially_different(
                    updates['venue'], record_venue, paper_title=updates['title']):
                kept.append(create_venue_warning(updates['venue'], record_venue))
        reference.update(updates)
        kept.append(repair_note(updates))
        cited_text = updates.get('title_citation_text') or ''
        changed = wording_differences(cited_text, updates['title']) if cited_text else []
        if changed:
            kept.append({
                'warning_type': 'title',
                'warning_details': format_title_mismatch(cited_text, updates['title']) + ' (wording differs: '
                + '; '.join(f"'{cited}' vs '{record}'" for cited, record in changed) + ')',
                'ref_title_correct': updates['title'],
            })
        return kept

    def _check_deposit_merge(self, reference, verified_data, errors) -> List[Dict[str, Any]]:
        """Replace the title finding when a deposited entry mixes two references.

        One title search, only for an entry of a deposited reference list whose
        DOI record has the cited authors but another title (see
        :mod:`refchecker.checkers.deposit_merge`).
        """
        errors = errors or []
        if not reference.get('deposit_source') or not isinstance(verified_data, dict) or not self.crossref:
            return errors
        if any((e.get('error_type') or '').startswith('author') for e in errors):
            return errors  # the DOI record is not by the cited authors
        if not any(e.get('error_type') == 'title' for e in errors) or \
                self._cited_doi(reference) not in self._record_dois(verified_data):
            return errors
        from refchecker.checkers import deposit_merge
        from refchecker.utils.text_utils import clean_title_for_search
        if not deposit_merge.is_candidate(reference, verified_data):
            return errors
        try:
            self.crossref._reset_lookup_failures()
            candidates = self.crossref.search_works(clean_title_for_search(reference['title']))
            if self.crossref._lookup_failure_count():
                return errors  # could not ask: the title error stands
        except Exception as exc:
            logger.debug('Deposit merge search failed: %s', exc)
            return errors
        other = deposit_merge.other_work(reference, verified_data, candidates)
        if other is None:
            return errors
        warning = deposit_merge.merge_warning(
            verified_data, str(verified_data.get('_matched_database') or 'CrossRef'), other, 'CrossRef')
        return [e for e in errors if 'title' not in (e.get('error_type'), e.get('warning_type'))] + [warning]

    def prefetch_dois(self, references: List[Dict[str, Any]]) -> int:
        """Fetch the Crossref records of many cited DOIs in a few requests.

        Only fills the memo the DOI lookup reads; a DOI without an answer goes
        through the ordinary single lookup, so results are the same without it.
        Returns the number of records fetched.
        """
        self._prefetch_citations(references)
        fetch = getattr(self.crossref, 'prefetch_works', None) if self.crossref else None
        if not callable(fetch):
            return 0
        dois = [doi for doi in (self._cited_doi(reference) for reference in references)
                if doi and not doi.startswith('10.48550/arxiv.')]
        try:
            return int(fetch(dois) or 0)
        except Exception as exc:
            logger.debug('DOI prefetch failed: %s', exc)
            return 0

    def _prefetch_citations(self, references: List[Dict[str, Any]]) -> None:
        """Ask PubMed for the cited places of references without an identifier (see _confirmed_by_pubmed)."""
        fetch = getattr(getattr(self, 'pubmed', None), 'prefetch_citations', None)
        if not callable(fetch):
            return
        try:
            fetch([reference for reference in references if not self._cited_doi(reference)])
        except Exception as exc:
            logger.debug('Citation matching failed: %s', exc)

    def _confirmed_by_pubmed(self, reference, attempted_apis):
        """The result for a citation that agrees with PubMed's record in every field, or None.

        Asking the other sources could not change it, so they are recorded as
        skipped: not asked, and not a negative answer.
        """
        confirm = getattr(getattr(self, 'pubmed', None), 'confirmed_citation', None)
        record = confirm(reference) if callable(confirm) else None
        if not isinstance(record, dict):
            return None
        self._append_attempted_api(attempted_apis, 'pubmed')
        self._note_source_answer('pubmed', STATE_FOUND)
        self._update_api_stats('pubmed', True, 0.0)
        answers = getattr(self._trace_local(), 'answers', None) or {}
        for name in self._source_names():
            if name not in answers:
                self._note_source_answer(name, STATE_SKIPPED, SKIP_CONFIRMED)
        return self._annotate_match_source(record, 'pubmed', self.pubmed), [], record.get('url') or None

    def _source_names(self) -> List[str]:
        """Names of the configured sources, in the order they are asked."""
        names = [key for key, _label, _checker in self._iter_local_db_checkers()]
        for name in ('semantic_scholar', 'crossref', 'openalex', 'pubmed', 'dblp', 'acl_anthology', 'paperclip',
                     'arxiv_citation', 'openreview', 'official_proceedings', 'institutional_reports', 'datacite'):
            if getattr(self, name, None):
                names.append(name)
        return names + list(getattr(self, 'extra_sources', None) or {})

    def _unsearchable_result(self, reference: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """The finding for a citation there is nothing to search for, or None.

        Either it describes no public work, or no title or identifier could
        be read from it. No source is asked, and none counts as a negative.
        """
        from refchecker.core.not_found_kind import (
            KIND_NOT_PUBLIC, KIND_UNPARSED, not_public_cue, not_public_error, unparsed_error,
        )
        cue = not_public_cue(reference)
        if cue is None:
            has_identifier = any(reference.get(key) for key in (
                'doi', 'url', 'cited_url', 'pmid', 'pmcid', 'arxiv_id', 'externalIds'))
            if (reference.get('title') or '').strip() or has_identifier:
                return None
            if self.arxiv_citation and self.arxiv_citation.is_arxiv_reference(reference):
                return None
        reason = KIND_NOT_PUBLIC if cue else KIND_UNPARSED
        for name in self._source_names():
            self._note_source_answer(name, STATE_NOT_APPLICABLE, reason)
        return not_public_error(cue) if cue else unparsed_error()

    def _locator_checker(self):
        """Looks up what stands at a cited place, or None without PubMed."""
        if not getattr(self, 'pubmed', None):
            return None
        from refchecker.core.locator_check import LocatorChecker
        return LocatorChecker(pubmed=self._place_checker().remembering(self.pubmed), email=self.contact_email,
                              use_crossref=bool(self.crossref))

    def _place_checker(self):
        """The one place checker of this instance: it keeps answers and pauses failing sources."""
        from refchecker.core.place_check import PlaceChecker
        return self.__dict__.setdefault('_place_checker_instance', PlaceChecker(
            crossref=getattr(self, 'crossref', None), datacite=getattr(self, 'datacite', None)))

    def find_cited_place(self, reference: Dict[str, Any], started: Optional[float] = None) -> Dict[str, Any]:
        """What stands at the cited page and DOI of an unmatched reference (see core.place_check). Never raises."""
        failed = [entry.get('name') for entry in (reference.get('_source_trace') or {}).get('failed') or []]
        limit = self.place_latest_start
        return self._place_checker().check(
            reference, pubmed=getattr(self, 'pubmed', None), use_crossref=bool(getattr(self, 'crossref', None)),
            email=getattr(self, 'contact_email', None), unavailable=failed,
            deadline=None if started is None or limit is None else started + limit)

    def _try_locator_match(self, reference, attempted_apis, failed_apis):
        """Find a citation with a translated title by its place in the journal."""
        if not getattr(self, 'pubmed', None) or not hasattr(self.pubmed, 'records_at_locator'):
            return None
        if any(api['name'] == 'pubmed' and api.get('active', True) for api in failed_apis):
            return None
        from refchecker.checkers.locator_match import cited_place, find_by_locator, locator_note
        if cited_place(reference) is None:
            return None
        try:
            record = find_by_locator(reference, self.pubmed)
        except Exception as exc:
            # PubMed answered the title search but not this one, so it has not
            # said that it does not hold the work.
            status = getattr(getattr(exc, 'response', None), 'status_code', None)
            failure = ('timeout' if isinstance(exc, requests.exceptions.Timeout)
                       else 'throttled' if status == 429 else 'server_error' if status and status >= 500 else 'other')
            self._append_attempted_api(attempted_apis, 'pubmed')
            self._note_source_answer('pubmed', STATE_FAILED, normalize_failure_reason(failure))
            failed_apis.append({
                'name': 'pubmed', 'instance': self.pubmed, 'failure_type': failure,
                'failure_detail': self._format_failure_detail('pubmed', failure, str(exc) or None), 'active': True,
            })
            return None
        if record is None:
            return None
        from refchecker.utils.text_utils import compare_authors
        errors = [locator_note(reference, record)]
        matches, message = compare_authors([a for a in reference.get('authors') or [] if a], record['authors'])
        if not matches:
            errors.append({
                'error_type': 'author', 'error_details': message,
                'ref_authors_correct': ', '.join(author['name'] for author in record['authors']),
            })
        record['_match_basis'] = 'locator'
        self._note_source_answer('pubmed', STATE_FOUND)
        return self._annotate_match_source(record, 'pubmed', self.pubmed), errors, record.get('url') or None

    def verify_reference(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Verify a reference and apply the shared severity policy."""
        from refchecker.utils.error_utils import apply_severity_policy
        verified_data, errors, url = self._verify_reference_impl(reference)
        return verified_data, apply_severity_policy(errors, reference), url

    def _verify_reference_impl(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Verify a reference and apply post-processing checks.

        This is the single entry point used by CLI, WebUI, and bulk paths.
        All verification logic lives here so every mode gets identical results.
        """
        started = time.monotonic()
        # Repair field swaps (venue-as-title, author-list-as-title, citation
        # tail stored as the venue) before anything compares these fields.
        # Applied here rather than in a caller because this is the one point
        # every path funnels through: the WebUI reaches the checker directly
        # and would otherwise skip the fixups. Idempotent, so paths that also
        # apply them earlier are unaffected.
        fixup_reference_fields(reference)
        # A reference verified before may hold a title read from its DOI
        # record: start again from the citation as it was parsed.
        from refchecker.utils.doi_title_repair import restore_parsed_fields
        restore_parsed_fields(reference)

        from refchecker.utils.same_work import without_identifiers, wrong_identifier
        self._open_source_trace(None, None)
        verified_data = None
        other_works: List[Tuple[str, Dict[str, Any]]] = []
        try:
            verified_data, errors, url = self._verify_reference_core(reference)
            errors = self._repair_title_from_doi(reference, verified_data, errors)
            errors = self._check_deposit_merge(reference, verified_data, errors)
            identifier = wrong_identifier(reference, verified_data)
            if identifier:
                # The identifier leads to another work: look for the cited one by its text.
                owner = verified_data
                verified_data, errors, url = self._verify_reference_core(without_identifiers(reference))
                errors = list(errors or []) + [self._wrong_identifier_error(identifier, owner, verified_data)]
            other_works = list(getattr(self._trace_local(), 'other_works', None) or [])
        finally:
            # Record which sources were asked and which could not answer, so
            # reports can tell "not found" from "could not check".
            self._stamp_source_trace(reference, verified_data)

        from refchecker.core.not_found_kind import describe_unmatched
        describe_unmatched(reference, errors, verified_data, url, self._locator_checker())

        # Post-process: ArXiv re-verify, independent ArXiv ID check
        verified_data, errors, url = self._postprocess_verification(
            verified_data, errors, url, reference,
        )

        # A fuzzy title match can hide a swapped word ('towards' for 'for',
        # 'Estimation' for 'Prediction'): say so instead of passing silently.
        self._add_title_wording_warning(verified_data, errors, reference)

        # The cited DOI is an identity claim of its own: report it when it
        # names another work or does not exist, even if the title matched.
        self._add_cited_doi_identity_error(verified_data, errors, reference)

        # Cross-attribution: after a primary match lands, ask the
        # secondary signal sources (Paperclip + Wikidata) whether they
        # also have this paper. Stamp the union as `_verified_by` so
        # the FE renders "via Semantic Scholar + Paperclip + Wikidata"
        # instead of single-source attribution. Cheap: Paperclip is a
        # single DOI/title lookup, Wikidata is a single SPARQL — both
        # gated on Paperclip being enabled / Wikidata being reachable.
        if isinstance(verified_data, dict):
            try:
                self._cross_verify_secondary(verified_data, reference)
            except Exception as e:
                logger.debug("Cross-attribution skipped: %s", e)

            # Say so when a group name kept the authors from being compared.
            from refchecker.utils.text_utils import group_comparison_note
            unread = group_comparison_note([name for name in reference.get('authors') or [] if name], verified_data.get('authors'))
            if unread and not any('author' in (error.get('error_type'), error.get('warning_type')) for error in errors or []):
                errors = list(errors or []) + [{'info_type': 'authors_not_compared', 'info_details': unread, 'note': True}]

        # Still unmatched: say what stands at the cited page and DOI, and which
        # work by the same authors a source returned instead.
        from refchecker.core.place_check import remark_on_other_work, remark_on_unmatched
        errors = remark_on_unmatched(
            reference, verified_data, errors, lambda: self.find_cited_place(reference, started))
        return verified_data, remark_on_other_work(reference, verified_data, errors, other_works), url

    def _wrong_identifier_error(self, identifier: str, owner: Dict[str, Any], found: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """The error for a cited DOI or PMID whose record, *owner*, is not the cited work."""
        title = owner.get('title') or ''
        title = title[0] if isinstance(title, list) and title else title
        error = {'error_type': identifier.split()[0].lower(),
                 'error_details': f"Cited {identifier} belongs to a different work: '{title}'"}
        dois = self._record_dois(found) if isinstance(found, dict) else []
        if dois and error['error_type'] == 'doi':
            error['ref_doi_correct'] = dois[0]
        return error

    def _open_source_trace(self, attempted_apis, failed_apis) -> None:
        """Remember the live attempt/failure lists of the verification running on this thread."""
        local = self._trace_local()
        local.attempted = attempted_apis
        local.failed = failed_apis
        local.answers = None if attempted_apis is None and failed_apis is None else {}
        local.other_works = []
        # The queries each source is sent for this reference (source_queries).
        if local.answers is None:
            _query_log.bind_query_log(None)
        else:
            _query_log.open_query_log()

    def _wants_pubmed_early(self, reference: Dict[str, Any]) -> bool:
        try:
            from refchecker.checkers.pubmed import looks_biomedical
            return looks_biomedical(reference)
        except Exception:
            return False

    def _stamp_source_trace(self, reference: Dict[str, Any], verified_data: Optional[Dict[str, Any]] = None) -> None:
        """Write a JSON-safe ``_source_trace`` onto the reference.

        ``queried`` lists every source that was actually called; ``failed``
        lists the ones that could not answer (rate limit, timeout, outage)
        with the failure type; ``answers`` gives every considered source's
        state (see ``refchecker.utils.source_trace``): ``matched``,
        ``found``, ``negative``, ``failed``, ``not_applicable`` or
        ``skipped``.
        """
        local = self.__dict__.get('_source_trace_local')
        attempted = getattr(local, 'attempted', None) if local is not None else None
        failed = getattr(local, 'failed', None) if local is not None else None
        answers = getattr(local, 'answers', None) if local is not None else None
        if attempted is None and failed is None:
            if local is not None:
                local.answers = None
            _query_log.bind_query_log(None)
            return
        try:
            failed_entries = []
            seen = set()
            for api in failed or []:
                if not api.get('active', True):
                    continue
                name = api.get('name', '')
                if name in seen:
                    continue
                seen.add(name)
                failed_entries.append({
                    'name': name,
                    'failure_type': str(api.get('failure_type') or ''),
                    'failure_detail': str(api.get('failure_detail') or '')[:200],
                })
            answers = {name: dict(entry) for name, entry in (answers or {}).items()}
            failed_names = {entry['name'] for entry in failed_entries}
            for entry in failed_entries:
                # Every failure reported to the user is a failed answer.
                answers[entry['name']] = {
                    'state': STATE_FAILED, 'reason': normalize_failure_reason(entry['failure_type']),
                }
            for name in attempted or []:
                state = (answers.get(name) or {}).get('state')
                if not state:
                    answers[name] = {'state': STATE_NEGATIVE, 'reason': ''}
                elif state == STATE_FAILED and name not in failed_names:
                    # Failed first, then answered on retry without a match.
                    answers[name] = {'state': STATE_NEGATIVE, 'reason': ''}
            matched = ''
            if isinstance(verified_data, dict):
                matched = str(verified_data.get('_matched_checker') or '')
            if matched:
                answers[matched] = {'state': STATE_MATCHED, 'reason': ''}
            queried = list(dict.fromkeys(
                [name for name in (attempted or []) if answers.get(name, {}).get('state') not in (STATE_NOT_APPLICABLE, STATE_SKIPPED)]
                + [entry['name'] for entry in failed_entries]
            ))
            # Candidate summaries serve only the near-miss diagnostics of an
            # unmatched reference; a matched one keeps just the queries, so
            # large runs do not hold every returned record in memory.
            queries = []
            for entry in _query_log.current_query_log() or []:
                entry = dict(entry)
                if matched:
                    entry.pop('candidates', None)
                queries.append(entry)
            reference['_source_trace'] = {'queried': queried, 'failed': failed_entries, 'answers': answers,
                                          'queries': queries}
        except Exception as exc:  # tracing must never affect verification
            logger.debug("Source trace skipped: %s", exc)
        finally:
            local.attempted = None
            local.failed = None
            local.answers = None
            _query_log.bind_query_log(None)

    def _cross_verify_secondary(self, verified_data: Dict[str, Any], reference: Dict[str, Any]) -> None:
        """Ask Paperclip + Wikidata whether they also confirm the matched paper.

        The primary verifier already stamped `_matched_database`. This
        adds any secondary confirmations to `_verified_by` so users see
        all sources that independently confirmed the same paper.

        Mutates `verified_data` in place — appending to `_verified_by`.
        Doesn't raise; any source that errors out is silently skipped.
        """
        primary = verified_data.get('_matched_database') or verified_data.get('_matched_checker') or 'verified'
        confirmations = [primary]

        # Canonical DOI for cross-source lookup: prefer the primary
        # verifier's DOI, fall back to the cited DOI.
        doi = (
            verified_data.get('doi')
            or verified_data.get('DOI')
            or (verified_data.get('ids') or {}).get('doi')
            or (verified_data.get('externalIds') or {}).get('DOI')
            or reference.get('doi')
        )
        if isinstance(doi, str):
            doi = doi.strip()
            for prefix in ('https://doi.org/', 'http://doi.org/', 'doi:'):
                if doi.lower().startswith(prefix):
                    doi = doi[len(prefix):]
                    break

        # --- Paperclip cross-check ---
        # Don't re-query when Paperclip WAS the primary source.
        if self.paperclip and 'paperclip' not in primary.lower() and 'Paperclip' != primary:
            try:
                pc_ref = dict(reference)
                if doi:
                    pc_ref['doi'] = doi
                pc_data, _pc_errors, _pc_url = self.paperclip.verify_reference(pc_ref)
                if pc_data:
                    confirmations.append('Paperclip')
            except Exception as e:
                logger.debug("Paperclip cross-check failed: %s", e)

        # --- Wikidata cross-check ---
        # Single SPARQL query: ?work wdt:P356 "<DOI>" — returns a binding
        # iff Wikidata has this paper as an entity. No auth required;
        # short timeout so a slow Wikidata can't drag verification.
        if doi:
            try:
                import requests
                sparql = (
                    'SELECT ?work WHERE { '
                    f'?work wdt:P356 "{doi.upper()}" . '
                    '} LIMIT 1'
                )
                resp = requests.get(
                    'https://query.wikidata.org/sparql',
                    params={'query': sparql, 'format': 'json'},
                    headers={
                        'User-Agent': 'RefChecker/0.7 (https://github.com/ArioMoniri/refchecker)',
                        'Accept': 'application/sparql-results+json',
                    },
                    timeout=4.0,
                )
                if resp.status_code == 200:
                    bindings = (resp.json().get('results') or {}).get('bindings') or []
                    if bindings:
                        confirmations.append('Wikidata')
            except Exception as e:
                logger.debug("Wikidata cross-check failed: %s", e)

        # Dedup-preserve-order. Stamp even on single-confirmation so the
        # FE always has the verified_by list (matches enrichment.py's
        # contract of falling back to [source_label]).
        seen = set()
        deduped = []
        for s in confirmations:
            key = (s or '').strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(s)
        verified_data['_verified_by'] = deduped

    def _verify_reference_core(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str]]:
        """Core verification logic — parallel API calls + retries + fallbacks."""
        # Check if this is a URL-only reference (should skip verification)
        authors = reference.get('authors', [])
        if authors and "URL Reference" in authors:
            logger.debug("Enhanced Hybrid: Skipping verification for URL reference")
            return None, [], reference.get('cited_url') or reference.get('url')
        
        title = reference.get('title', '').strip()
        cited_url = reference.get('cited_url') or reference.get('url')
        if not title and cited_url and not self._cited_doi(reference):
            logger.debug(f"Enhanced Hybrid: Skipping verification for URL-only reference: {cited_url}")
            return None, [], cited_url
        
        failed_apis = []
        attempted_apis = []
        self._open_source_trace(attempted_apis, failed_apis)
        unsearchable = self._unsearchable_result(reference)
        if unsearchable is not None:
            return None, [unsearchable], None
        db_not_found = False
        incomplete_data = None
        is_arxiv = self.arxiv_citation and self.arxiv_citation.is_arxiv_reference(reference)
        preferred_crossref_result = None

        # A publication DOI selects the cited version even when an arXiv URL
        # provides an accessible copy. ArXiv DOIs still select the preprint.
        doi = self._cited_doi(reference)
        if doi and not doi.startswith('10.48550/arxiv.') and self.crossref:
            reference = dict(reference, doi=doi)
            self._append_attempted_api(attempted_apis, 'crossref')
            data, errors, url, success, failure_type, failure_detail = self._try_api(
                'crossref', self.crossref, reference,
            )
            if success:
                preferred_crossref_result = (data, errors, url)
                if (
                    data is not None
                    and self._is_cited_publication_match(data, reference)
                    and self._is_data_complete(data, reference)
                ):
                    return data, errors, url
            elif failure_type not in ('none', 'not_found'):
                failed_apis.append({
                    'name': 'crossref',
                    'instance': self.crossref,
                    'failure_type': failure_type,
                    'failure_detail': failure_detail,
                    'active': True,
                })
        
        # A structured reference without a title (publisher deposits often
        # give only author, year, journal, volume, page and DOI) is identified
        # by its DOI alone. A title or author search would only find some
        # other paper by the same author, so stop after the DOI lookups.
        if not title and doi:
            if preferred_crossref_result is not None and preferred_crossref_result[0] is not None:
                return preferred_crossref_result
            if getattr(self, 'datacite', None):
                dc_result = self._call_direct('datacite', self.datacite, reference, attempted_apis, failed_apis)
                if dc_result is not None:
                    return dc_result
            active_failures = [api for api in failed_apis if api.get('active', True)]
            sources_checked, sources_negative = self._source_counts(attempted_apis, active_failures)
            return None, [{
                'error_type': 'unverified',
                'error_details': self._build_unverified_error_details(attempted_apis, active_failures),
                'sources_checked': sources_checked,
                'sources_negative': sources_negative,
            }], None

        # ── PHASE 1: Parallel API calls ──
        
        if is_arxiv:
            # For explicit ArXiv refs, the cited ArXiv ID/URL is the source of
            # truth. Verify it before local DB title search so a clean-looking
            # database match cannot hide a wrong cited ArXiv target.
            result = self._verify_arxiv_parallel(reference, failed_apis, attempted_apis)
            if result is not None:
                return self._handle_arxiv_result(result, reference)

            # ArXiv was unavailable or returned no result; fall back to local
            # DB lookups so offline/bulk runs can still verify by metadata.
            for local_key, _, local_checker in self._iter_local_db_checkers():
                self._append_attempted_api(attempted_apis, local_key)
                verified_data, errors, url, success, failure_type, failure_detail = self._try_api(
                    local_key,
                    local_checker,
                    reference,
                )
                if success:
                    if not self._has_major_author_discrepancy(errors):
                        return verified_data, errors, url
                    logger.debug(
                        "Enhanced Hybrid: %s has major author discrepancy for ArXiv ref, falling back to ArXiv citation",
                        local_key,
                    )
                elif failure_type == 'not_found' and local_key == 'local_s2':
                    # Only S2 local DB is treated as "global coverage" for skip-SS optimization.
                    # Other local DBs (OpenAlex/CrossRef/DBLP) are partial and should not suppress
                    # Semantic Scholar API attempts when they return not_found.
                    db_not_found = self._local_db_miss_is_authoritative(local_checker)
                elif failure_type not in ('none', 'not_found'):
                    failed_apis.append({
                        'name': local_key,
                        'instance': local_checker,
                        'failure_type': failure_type,
                        'failure_detail': failure_detail,
                        'active': True,
                    })
        else:
            # Non-ArXiv: try local DB first (instant), then parallel remote APIs
            for local_key, _, local_checker in self._iter_local_db_checkers():
                self._append_attempted_api(attempted_apis, local_key)
                verified_data, errors, url, success, failure_type, failure_detail = self._try_api(
                    local_key,
                    local_checker,
                    reference,
                )
                if success:
                    return verified_data, errors, url
                if failure_type not in ('none', 'not_found'):
                    failed_apis.append({
                        'name': local_key,
                        'instance': local_checker,
                        'failure_type': failure_type,
                        'failure_detail': failure_detail,
                        'active': True,
                    })
                elif failure_type == 'not_found' and local_key == 'local_s2':
                    # See note above: only local_s2 controls skip_ss behavior.
                    db_not_found = self._local_db_miss_is_authoritative(local_checker)
            
            confirmed = self._confirmed_by_pubmed(reference, attempted_apis)
            if confirmed is not None:
                return confirmed

            # Skip SS API when the 233M-paper local DB returned not_found —
            # if it's not in the DB, it's almost certainly not on SS either.
            result, incomplete_data = self._verify_non_arxiv_parallel(reference, failed_apis, attempted_apis, skip_ss=db_not_found)
            if result is not None:
                return result
        
        # Store incomplete results for Phase 3 fallback (thread-safe: returned
        # as local values from _verify_non_arxiv_parallel, not shared state)
        crossref_result = (incomplete_data or {}).get('crossref') or preferred_crossref_result
        openalex_result = incomplete_data.get('openalex') if incomplete_data else None
        
        # PHASE 2: If no API succeeded in Phase 1, retry failed APIs.
        # Skip retries when the local DB definitively returned not_found —
        # if a paper isn't in a 233M-paper database, retrying throttled
        # remote APIs is almost certainly wasted time and the main cause
        # of verification timeouts.
        if failed_apis and self.local_db and db_not_found:
            logger.debug(f"Enhanced Hybrid: Skipping Phase 2 retries — local DB (233M papers) returned not_found, retrying remote APIs is unlikely to help")
        elif failed_apis:
            logger.debug(f"Enhanced Hybrid: Phase 1 complete, no success. Retrying {len(failed_apis)} failed APIs")
            
            # Sort failed APIs to prioritize Semantic Scholar retries
            retryable_failures = [
                api for api in failed_apis
                if api.get('failure_type') in ('throttled', 'timeout', 'server_error') and api.get('active', True)
            ]
            semantic_scholar_retries = [api for api in retryable_failures if api['name'] == 'semantic_scholar']
            other_retries = [api for api in retryable_failures if api['name'] != 'semantic_scholar']
            
            # Try other APIs first, then Semantic Scholar
            retry_order = other_retries + semantic_scholar_retries
            
            for failed_api in retry_order:
                api_name = failed_api['name']
                api_instance = failed_api['instance']
                failure_type = failed_api['failure_type']

                # Use base delay for first retry of each API
                delay = min(self.retry_base_delay, self.max_retry_delay)
                
                # Add jitter to prevent thundering herd (±25% randomization)
                jitter = delay * 0.25 * (2 * random.random() - 1)
                final_delay = max(0.5, delay + jitter)
                
                logger.debug(f"Enhanced Hybrid: Waiting {final_delay:.1f}s before retrying {api_name} after {failure_type} failure")
                time.sleep(final_delay)
                with self._api_time_lock:
                    self._api_retry_sleep_time += final_delay
                
                logger.debug(f"Enhanced Hybrid: Retrying {api_name}")
                self._append_attempted_api(attempted_apis, api_name)
                verified_data, errors, url, success, retry_failure_type, retry_failure_detail = self._try_api(api_name, api_instance, reference, is_retry=True)
                if success:
                    logger.debug(f"Enhanced Hybrid: {api_name} succeeded on retry after {failure_type} (delay: {final_delay:.1f}s)")
                    return verified_data, errors, url

                failed_api['failure_type'] = retry_failure_type
                failed_api['failure_detail'] = retry_failure_detail
                failed_api['active'] = retry_failure_type not in ('none', 'not_found')
                
                # Semantic Scholar needs no extra rounds here: every request
                # already goes through the shared limiter, which retries 429 /
                # 5xx / timeouts with Retry-After or exponential back-off
                # (refchecker.utils.semantic_scholar_http).

        # PubMed as a last resort for references it was not asked about yet
        # (those that did not look biomedical): medical works without DOIs or
        # outside the other indexes are only found there.
        if getattr(self, 'pubmed', None) and 'pubmed' not in attempted_apis:
            self._append_attempted_api(attempted_apis, 'pubmed')
            pm_data, pm_errors, pm_url, success, failure_type, failure_detail = self._try_api(
                'pubmed', self.pubmed, reference,
            )
            if success and self._is_data_complete(pm_data, reference):
                return pm_data, pm_errors, pm_url
            if not success and failure_type not in ('none', 'not_found'):
                failed_apis.append({
                    'name': 'pubmed',
                    'instance': self.pubmed,
                    'failure_type': failure_type,
                    'failure_detail': failure_detail,
                    'active': True,
                })

        # A translated title cannot be found by title; its place in the
        # journal identifies it.
        locator_result = self._try_locator_match(reference, attempted_apis, failed_apis)
        if locator_result is not None:
            return locator_result

        # Prefer authoritative proceedings to incomplete database metadata.
        if getattr(self, 'official_proceedings', None):
            self._append_attempted_api(attempted_apis, 'official_proceedings')
            proceedings_data, proceedings_errors, proceedings_url, success, failure_type, failure_detail = self._try_api(
                'official_proceedings', self.official_proceedings, reference,
            )
            if success:
                return proceedings_data, proceedings_errors, proceedings_url
            if failure_type not in ('none', 'not_found'):
                failed_apis.append({
                    'name': 'official_proceedings',
                    'failure_type': failure_type,
                    'failure_detail': failure_detail,
                    'active': True,
                })

        # PHASE 3: If all APIs failed or returned incomplete data, use best available incomplete data as fallback
        incomplete_results = [r for r in [crossref_result, openalex_result] if r is not None]
        if incomplete_results:
            # Prefer CrossRef over OpenAlex for incomplete data (usually more reliable)
            best_incomplete = crossref_result if crossref_result else openalex_result
            logger.debug("Enhanced Hybrid: No complete data found, using incomplete data as fallback")
            return best_incomplete

        # PHASE 3.3: Official institutional indexes for technical reports.
        if getattr(self, 'institutional_reports', None):
            report_result = self._call_direct(
                'institutional_reports', self.institutional_reports, reference, attempted_apis, failed_apis,
            )
            if report_result is not None:
                logger.debug("Enhanced Hybrid: Institutional report verification succeeded")
                return report_result

        # PHASE 3.5: DataCite fallback. CrossRef/OpenAlex/Semantic Scholar
        # only inconsistently index DOIs registered through DataCite
        # (Zenodo, Figshare, OSF, Dryad, …) — if the reference carries
        # such a DOI and nothing above resolved it, ask DataCite directly
        # before giving up. Cheap: a single unauthenticated GET, and it's
        # a no-op (returns None fast) for any DOI it doesn't have, so this
        # never slows down the common CrossRef-covered case.
        if getattr(self, 'datacite', None):
            dc_result = self._call_direct('datacite', self.datacite, reference, attempted_apis, failed_apis)
            if dc_result is not None:
                logger.debug("Enhanced Hybrid: DataCite verification succeeded")
                return dc_result

        # PHASE 3.7: optional sources the user turned on.
        for name, checker in (getattr(self, 'extra_sources', None) or {}).items():
            self._append_attempted_api(attempted_apis, name)
            data, errors, url, success, failure_type, failure_detail = self._try_api(name, checker, reference)
            if success and self._is_data_complete(data, reference):
                return data, errors, url
            if not success and failure_type not in ('none', 'not_found'):
                failed_apis.append({
                    'name': name, 'instance': checker, 'failure_type': failure_type,
                    'failure_detail': failure_detail, 'active': True,
                })

        # If all APIs failed, return unverified with source tracking metadata
        active_failures = [api for api in failed_apis if api.get('active', True)]
        failed_count = len(active_failures)
        failed_api_names = {api['name'] for api in active_failures}
        failure_reason = self._build_unverified_error_details(attempted_apis, active_failures)
        sources_checked, sources_negative = self._source_counts(attempted_apis, active_failures)
        
        if failed_count > 0:
            logger.debug(f"Enhanced Hybrid: Verification ended with {failed_count} active checker failures after {sources_checked} attempts")
        else:
            logger.debug("Enhanced Hybrid: All available APIs failed to verify reference")
        
        # PHASE 4: If the reference has a URL, try web page verification as final fallback.
        # This handles non-academic references (websites, datasets, tools) whose
        # cited URL is valid and contains the reference title.
        #
        # When the reference only carries a DOI (no explicit 'url'/'cited_url'
        # field — common for DOI-only citations to non-paper sources that
        # neither CrossRef/OpenAlex/S2 nor DataCite resolved), synthesize the
        # doi.org URL so this last-resort page-content check still fires
        # instead of silently skipping straight to "unverified".
        web_url = reference.get('cited_url') or reference.get('url', '')
        if not web_url:
            cited_doi = reference.get('doi')
            if cited_doi and is_valid_doi_format(normalize_doi(cited_doi)):
                web_url = construct_doi_url(cited_doi)
        if web_url and web_url.startswith('http'):
            try:
                from refchecker.checkers.webpage_checker import WebPageChecker
                webpage_checker = WebPageChecker()
                wp_data, wp_errors, wp_url = webpage_checker.verify_raw_url_for_unverified_reference(reference)
                if wp_data:
                    logger.debug(f"Enhanced Hybrid: Web page verification succeeded for {web_url}")
                    return wp_data, wp_errors, wp_url
                else:
                    logger.debug(f"Enhanced Hybrid: Web page verification did not confirm reference")
                    # Build error list: include both a URL-specific error and the
                    # underlying unverified error so the user sees *why* it failed.
                    errors_out = []
                    if wp_errors:
                        subreason = wp_errors[0].get('error_details', '')
                        errors_out.append({
                            'error_type': 'unverified',
                            'error_details': failure_reason,
                            'sources_checked': sources_checked,
                            'sources_negative': sources_negative,
                        })
                        url_msg = self._url_failure_message(subreason, web_url)
                        errors_out.append({
                            # An unread page is no evidence against the reference.
                            'error_type': 'unverified' if 'URL references paper' in subreason
                            or 'could not be accessed' in subreason else 'url',
                            'error_details': url_msg,
                        })
                    else:
                        errors_out.append({
                            'error_type': 'unverified',
                            'error_details': failure_reason,
                            'sources_checked': sources_checked,
                            'sources_negative': sources_negative,
                        })
                    return None, errors_out, wp_url
            except Exception as exc:
                logger.debug(f"Enhanced Hybrid: Web page verification failed: {exc}")

        return None, [{
            'error_type': 'unverified',
            'error_details': failure_reason,
            'sources_checked': sources_checked,
            'sources_negative': sources_negative,
        }], None
    
    def _try_openreview_search(self, reference: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], Optional[str], bool, str, str]:
        """
        Try to verify reference using OpenReview search
        
        Returns:
            Tuple of (verified_data, errors, url, success, failure_type, failure_detail)
        """
        if not self.openreview:
            return None, [], None, False, 'none', ''
        
        start_time = time.time()
        failure_type = 'none'
        
        try:
            verified_data, errors, url = self.openreview.verify_reference_by_search(reference)
            duration = time.time() - start_time

            # The forum URL here came from OpenReview's own search, not from
            # the citation.  When its metadata cannot be fetched (API error,
            # browser-verification page) the checker answers "unverified:
            # Paper not found on OpenReview".  That is a failed lookup, not a
            # finding about the reference: returning it as a result would
            # replace the summary of what every other source said.
            if verified_data is None and errors and all(
                (error.get('error_type') or '') in ('unverified', 'api_failure') for error in errors
            ):
                self._update_api_stats('openreview', False, duration)
                logger.debug(
                    f"Enhanced Hybrid: OpenReview search hit could not be read in {duration:.2f}s; "
                    "treating as a failed lookup"
                )
                return None, [], None, False, 'other', self._format_failure_detail(
                    'openreview',
                    'other',
                    'search result metadata could not be retrieved',
                )

            # Consider it successful if we found data or verification errors
            success = verified_data is not None or len(errors) > 0
            self._update_api_stats('openreview', success, duration)
            
            if success:
                logger.debug(f"Enhanced Hybrid: OpenReview search successful in {duration:.2f}s, URL: {url}")
                return verified_data, errors, url, True, 'none', ''
            else:
                logger.debug(f"Enhanced Hybrid: OpenReview search found no results in {duration:.2f}s")
                return None, [], None, False, 'not_found', ''
                
        except requests.exceptions.Timeout as e:
            duration = time.time() - start_time
            self._update_api_stats('openreview', False, duration)
            failure_type = 'timeout'
            logger.debug(f"Enhanced Hybrid: OpenReview search timed out in {duration:.2f}s: {e}")
            return None, [], None, False, failure_type, self._format_failure_detail(
                'openreview',
                failure_type,
                str(e) or None,
            )
            
        except requests.exceptions.RequestException as e:
            duration = time.time() - start_time
            self._update_api_stats('openreview', False, duration)
            
            # Check if it's a rate limiting error
            if hasattr(e, 'response') and e.response is not None:
                if e.response.status_code in [429, 503]:
                    failure_type = 'throttled'
                elif e.response.status_code >= 500:
                    failure_type = 'server_error'
                else:
                    failure_type = 'other'
            else:
                failure_type = 'other'
            
            logger.debug(f"Enhanced Hybrid: OpenReview search failed in {duration:.2f}s: {type(e).__name__}: {e}")
            return None, [], None, False, failure_type, self._format_failure_detail(
                'openreview',
                failure_type,
                str(e) or None,
            )
            
        except Exception as e:
            duration = time.time() - start_time
            self._update_api_stats('openreview', False, duration)
            failure_type = 'other'
            logger.debug(f"Enhanced Hybrid: OpenReview search error in {duration:.2f}s: {type(e).__name__}: {e}")
            return None, [], None, False, failure_type, self._format_failure_detail(
                'openreview',
                failure_type,
                str(e) or None,
            )
    
    def get_performance_stats(self) -> Dict[str, Any]:
        """
        Get performance statistics for all APIs
        
        Returns:
            Dictionary with performance statistics
        """
        stats = {}
        for api_name, api_stats in self.api_stats.items():
            total_calls = api_stats['success'] + api_stats['failure']
            if total_calls > 0:
                success_rate = api_stats['success'] / total_calls
                stats[api_name] = {
                    'success_rate': success_rate,
                    'total_calls': total_calls,
                    'avg_time': api_stats['avg_time'],
                    'success_count': api_stats['success'],
                    'failure_count': api_stats['failure']
                }
            else:
                stats[api_name] = {
                    'success_rate': 0,
                    'total_calls': 0,
                    'avg_time': 0,
                    'success_count': 0,
                    'failure_count': 0
                }
        return stats
    
    def log_performance_summary(self):
        """Log a summary of API performance statistics (only if debug mode is enabled)"""
        if not self.debug_mode:
            return
            
        stats = self.get_performance_stats()
        logger.info("Enhanced Hybrid API Performance Summary:")
        for api_name, api_stats in stats.items():
            if api_stats['total_calls'] > 0:
                logger.info(f"  {api_name}: {api_stats['success_rate']:.2%} success rate, "
                           f"{api_stats['total_calls']} calls, {api_stats['avg_time']:.2f}s avg")
            else:
                logger.info(f"  {api_name}: not used")
    
    def normalize_paper_title(self, title: str) -> str:
        """
        Normalize paper title for comparison (delegates to Semantic Scholar checker)
        """
        if self.semantic_scholar:
            return self.semantic_scholar.normalize_paper_title(title)
        else:
            # Use the centralized normalization function from text_utils
            from refchecker.utils.text_utils import normalize_paper_title as normalize_title
            return normalize_title(title)
    
    def compare_authors(self, cited_authors: List[str], correct_authors: List[Any]) -> Tuple[bool, str]:
        """
        Compare author lists (delegates to shared utility)
        """
        from refchecker.utils.text_utils import compare_authors
        return compare_authors(cited_authors, correct_authors)

# Backward compatibility alias
HybridReferenceChecker = EnhancedHybridReferenceChecker
