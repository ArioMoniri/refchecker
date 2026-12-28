"""Structured report building for reference checker results.

Handles text, JSON, JSONL, CSV export and hallucination assessment.
Extracted from ArxivReferenceChecker to keep report logic isolated.
"""

from __future__ import annotations

import csv
import datetime
import json
import logging
import re
import sys
from typing import Any, Dict, IO, List, Optional

from refchecker.core.hallucination_policy import (
    _detect_garbled_metadata, check_author_hallucination, nothing_to_assess,
)
from refchecker.utils.cli_support import write_file_atomically
from refchecker.utils.extraction_status import (
    EXTRACTION_FAILED_STATUS,
    EXTRACTION_OK_STATUS,
    is_extraction_failure_record,
)
from refchecker.utils.text_utils import display_reference_value

logger = logging.getLogger(__name__)


class ReportBuilder:
    """Build and write structured reports from reference-checker error entries."""

    def __init__(
        self,
        report_file: Optional[str] = None,
        report_format: str = 'json',
        llm_verifier: Optional[Any] = None,
        web_searcher: Optional[Any] = None,
        # Deprecated parameters kept for backward compatibility
        scan_mode: str = 'standard',
        only_flagged: bool = False,
    ):
        self.report_file = report_file
        self.report_format = report_format
        self.llm_verifier = llm_verifier
        self.web_searcher = web_searcher
        #: Where ``report_file='-'`` goes; the CLI sets it because its messages move to stderr then.
        self.stdout: Optional[IO] = None

    def _derive_flag_level(self, assessment: Dict[str, Any]) -> str:
        """Map an assessment to a rollup severity level."""
        level = (assessment.get('level') or '').lower()
        if level in {'low', 'medium', 'high'}:
            return level

        verdict = (assessment.get('verdict') or '').upper()
        if verdict == 'LIKELY':
            return 'high'
        if verdict == 'UNCERTAIN':
            return 'medium'
        return 'none'

    def _assessment_matches_record(self, record: Dict[str, Any], assessment: Dict[str, Any]) -> bool:
        """Return True when a cached assessment appears to belong to this record."""
        if not assessment:
            return False

        title = (record.get('ref_title') or '').strip()
        if not title:
            return True

        web_search = assessment.get('web_search') or {}
        query = (web_search.get('query') or '').strip()
        if query and title not in query:
            return False

        explanation = (assessment.get('explanation') or '').strip()
        quoted_title = re.search(r'"([^"]+)"', explanation)
        if quoted_title:
            return quoted_title.group(1).strip().lower() == title.lower()

        return True

    def _derive_reason_codes(self, record: Dict[str, Any], assessment: Dict[str, Any]) -> List[str]:
        """Extract stable signal labels for paper-level hallucination rollups."""
        explicit_reasons = assessment.get('reasons') or assessment.get('signals') or []
        if explicit_reasons:
            return [str(reason) for reason in explicit_reasons if reason]

        reasons: List[str] = []
        error_type = (record.get('error_type') or '').lower()
        error_details = (record.get('error_details') or '').lower()
        web_search = assessment.get('web_search') or {}

        if error_type in {'unverified', 'multiple', 'url'} or any(
            keyword in error_details
            for keyword in ('unverified', 'could not be verified', 'could not verify')
        ):
            reasons.append('unverified')

        if any(keyword in error_details for keyword in ('non-existent', 'does not reference')):
            reasons.append('url_verification_failed')

        if error_type in {'arxiv_id', 'arxiv', 'doi'} or any(
            keyword in error_details for keyword in ('arxiv id', 'doi mismatch', 'incorrect arxiv id')
        ):
            reasons.append('identifier_conflict')

        if 'author' in error_details:
            reasons.append('author_mismatch')
        if 'title' in error_details:
            reasons.append('title_mismatch')
        if 'venue' in error_details:
            reasons.append('venue_mismatch')
        if 'year' in error_details:
            reasons.append('year_mismatch')

        if web_search.get('found') is False or (web_search.get('verdict') or '').upper() == 'NOT_FOUND':
            reasons.append('web_search_not_found')

        if not reasons:
            reasons.append(error_type or 'hallucination_candidate')

        # Preserve first-seen order while de-duplicating.
        return list(dict.fromkeys(reasons))

    # ------------------------------------------------------------------
    # Payload construction
    # ------------------------------------------------------------------

    def build_structured_report_records(self, errors: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Convert collected error entries into report records.

        Hallucination assessment:
        - Uses pre-computed assessments from inline checks (CLI / WebUI / bulk).
        - For entries without an assessment, runs only the deterministic
          author-overlap check (no LLM) to avoid blocking report generation.
        """
        records = []
        for error_entry in errors:
            record = dict(error_entry)
            if is_extraction_failure_record(record):
                # Paper-level status record (no reference to assess).
                records.append(record)
                continue
            assessment = record.get('hallucination_assessment')

            # Only run the fast deterministic check for entries that were
            # never assessed.  LLM-based checks are done inline during
            # verification and should already be stored on the entry.
            if assessment is None and nothing_to_assess(record):
                records.append(record)
                continue
            if assessment is None:
                assessment = _detect_garbled_metadata(record)
                if assessment:
                    record['hallucination_assessment'] = assessment
            if assessment is None:
                assessment = check_author_hallucination(record)
                if assessment:
                    record['hallucination_assessment'] = assessment

            records.append(record)

        return records

    def build_paper_rollups(self, records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Build per-paper triage summaries from structured records."""
        rollups: Dict[str, Dict[str, Any]] = {}
        level_rank = {'none': 0, 'low': 1, 'medium': 2, 'high': 3}

        for record in records:
            # The id of a local file is its name without folder and extension,
            # so 'a/paper.pdf' and 'b/paper.pdf' are told apart by the address.
            key = (record.get('source_paper_id'), record.get('source_url')) if record.get('source_paper_id') \
                else record.get('source_url') or record.get('source_title')
            if not key:
                continue

            rollup = rollups.setdefault(key, {
                'source_paper_id': record.get('source_paper_id', ''),
                'source_title': record.get('source_title', ''),
                'source_authors': record.get('source_authors', ''),
                'source_year': record.get('source_year'),
                'source_url': record.get('source_url', ''),
                'total_records': 0,
                'flagged_records': 0,
                'extraction_status': EXTRACTION_OK_STATUS,
                'max_flag_level': 'none',
                'error_type_counts': {},
                'reason_counts': {},
            })

            rollup['total_records'] += 1
            if is_extraction_failure_record(record):
                rollup['extraction_status'] = EXTRACTION_FAILED_STATUS

            error_type = record.get('error_type') or 'unknown'
            rollup['error_type_counts'][error_type] = rollup['error_type_counts'].get(error_type, 0) + 1

            assessment = record.get('hallucination_assessment', {}) or {}
            if assessment.get('verdict') == 'LIKELY':
                rollup['flagged_records'] += 1
                level = self._derive_flag_level(assessment)
                if level_rank.get(level, 0) > level_rank.get(rollup['max_flag_level'], 0):
                    rollup['max_flag_level'] = level
                for reason in self._derive_reason_codes(record, assessment):
                    rollup['reason_counts'][reason] = rollup['reason_counts'].get(reason, 0) + 1

        result = []
        for rollup in rollups.values():
            rollup['has_flagged_records'] = rollup['flagged_records'] > 0
            rollup['error_type_counts'] = dict(sorted(
                rollup['error_type_counts'].items(),
                key=lambda item: (-item[1], item[0]),
            ))
            rollup['reason_counts'] = dict(sorted(
                rollup['reason_counts'].items(),
                key=lambda item: (-item[1], item[0]),
            ))
            result.append(rollup)

        result.sort(
            key=lambda item: (
                -item['flagged_records'],
                -item['total_records'],
                item['source_title'] or '',
            )
        )
        return result

    @staticmethod
    def _add_ai_checks(paper_rollups: List[Dict[str, Any]], ai_checks: List[Dict[str, Any]]) -> None:
        """Put ``ai_detection`` and ``watermark`` in the entry of their paper; one without findings gets an entry."""
        by_id = {(paper['source_paper_id'], paper['source_url']): paper for paper in paper_rollups}
        for item in ai_checks:
            key = (item['source_paper_id'], item['source_url'])
            paper = by_id.get(key)
            if paper is None:
                paper = {'total_records': 0, 'flagged_records': 0, 'has_flagged_records': False,
                         'extraction_status': EXTRACTION_OK_STATUS, 'max_flag_level': 'none',
                         'error_type_counts': {}, 'reason_counts': {}}
                paper_rollups.append(paper)
                by_id[key] = paper
            for name, value in item.items():
                paper[name] = value if name in ('ai_detection', 'watermark') else paper.get(name) or value

    def build_structured_report_payload(
        self,
        errors: List[Dict[str, Any]],
        stats: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Build the structured summary, paper rollups, and records payload.

        *stats* should contain the keys: total_papers_processed,
        total_references_processed, total_errors_found, total_warnings_found,
        total_info_found, total_unverified_refs.
        """
        records = self.build_structured_report_records(errors)
        paper_rollups = self.build_paper_rollups(records)
        papers_with_records = len(paper_rollups)
        self._add_ai_checks(paper_rollups, stats.get('ai_checks') or [])
        summary = {
            'total_papers_processed': stats.get('total_papers_processed', 0),
            'total_references_processed': stats.get('total_references_processed', 0),
            'total_errors_found': stats.get('total_errors_found', 0),
            'total_warnings_found': stats.get('total_warnings_found', 0),
            'total_info_found': stats.get('total_info_found', 0),
            'total_unverified_refs': stats.get('total_unverified_refs', 0),
            'records_written': len(records),
            'papers_with_records': papers_with_records,
            'papers_extraction_failed': sum(
                1 for record in records if is_extraction_failure_record(record)
            ),
            'incomplete_extractions': list(stats.get('incomplete_extractions') or []),
        }

        flagged_records = [
            record for record in records
            if record.get('hallucination_assessment', {}).get('verdict') == 'LIKELY'
        ]
        summary['flagged_records'] = len(flagged_records)
        summary['flagged_papers'] = sum(1 for paper in paper_rollups if paper['flagged_records'] > 0)

        return {
            'summary': summary,
            'papers': paper_rollups,
            'records': records,
        }

    # ------------------------------------------------------------------
    # Console output
    # ------------------------------------------------------------------

    def build_hallucination_console_lines(self, payload: Dict[str, Any], max_papers: int = 5) -> List[str]:
        """Build a compact summary of hallucination candidates for console output."""
        summary = payload['summary']
        flagged_count = summary.get('flagged_records', 0)

        if flagged_count == 0:
            return []

        flagged_papers = [paper for paper in payload['papers'] if paper.get('flagged_records', 0) > 0]

        lines = [
            "",
            "HALLUCINATION CANDIDATES",
            "-" * 60,
            f"Flagged references: {flagged_count}",
        ]

        if flagged_papers:
            lines.append("Top flagged papers:")
            for paper in flagged_papers[:max_papers]:
                title = paper.get('source_title') or paper.get('source_paper_id') or 'Unknown paper'
                max_flag_level = (paper.get('max_flag_level') or 'none').upper()
                reasons = ', '.join(list((paper.get('reason_counts') or {}).keys())[:3])
                lines.append(
                    f"[{max_flag_level}] {title} ({paper.get('flagged_records', 0)}/{paper.get('total_records', 0)} flagged)"
                )
                if reasons:
                    lines.append(f"    Signals: {reasons}")

            remaining = len(flagged_papers) - max_papers
            if remaining > 0:
                lines.append(f"... plus {remaining} more flagged paper(s)")

        return lines

    def print_hallucination_console_summary(self, payload: Dict[str, Any]) -> None:
        """Print a compact bulk triage summary for hallucination scans."""
        for line in self.build_hallucination_console_lines(payload):
            print(line)

    # ------------------------------------------------------------------
    # File output
    # ------------------------------------------------------------------

    def write_structured_report(self, payload: Dict[str, Any]) -> None:
        """Write structured output to report_file.

        When *report_file* is set the report goes to that path, or to standard
        output for ``-``. Raises ``OSError`` when it cannot be written.
        """
        if not self.report_file:
            return

        records = payload['records']
        paper_rollups = payload['papers']
        summary = payload['summary']

        if self.report_file == '-':
            self._write_to_handle(self.stdout or sys.stdout, records, paper_rollups, summary)
            return
        # newline='': the csv module writes its own line ends.
        write_file_atomically(
            self.report_file, lambda f: self._write_to_handle(f, records, paper_rollups, summary),
            errors='replace', newline='' if self.report_format == 'csv' else None,
        )

    def _write_to_handle(
        self, f: IO, records: List[Dict[str, Any]],
        paper_rollups: List[Dict[str, Any]], summary: Dict[str, Any],
    ) -> None:
        """Write the report to an open file handle (file or stdout)."""
        if self.report_format == 'csv':
            self._write_csv(f, records)
        elif self.report_format == 'jsonl':
            for record in records:
                f.write(json.dumps(record, ensure_ascii=False) + '\n')
            for paper in paper_rollups:
                if 'ai_detection' in paper or 'watermark' in paper:
                    # A line about the paper, after the lines about its references.
                    f.write(json.dumps({'record_type': 'ai_checks', **{
                        key: paper[key] for key in ('source_paper_id', 'source_title', 'source_url', 'ai_detection', 'watermark')
                        if key in paper}}, ensure_ascii=False) + '\n')
        elif self.report_format == 'json':
            json_payload = {
                'generated_at': datetime.datetime.utcnow().isoformat() + 'Z',
                'summary': summary,
                'papers': paper_rollups,
                'records': records,
            }
            json.dump(json_payload, f, indent=2, ensure_ascii=False)
            f.write('\n')
        elif self.report_format == 'ris':
            # Reference-manager import (Zotero / EndNote / Mendeley): the
            # verifier-corrected entries only. Shared by CLI and bulk; the
            # WebUI's RIS export / "Send to Zotero" are the same data.
            from refchecker.utils.ris_export import records_to_ris
            f.write(records_to_ris(records))
        else:
            # text format (default for hallucination mode)
            self._write_text(f, records, summary)
            from refchecker.core.ai_checks import report_lines
            for paper in paper_rollups:
                lines = report_lines(paper)
                if lines:
                    f.write('\n' + (paper.get('source_title') or paper.get('source_paper_id') or '') + '\n')
                    f.write('\n'.join(lines) + '\n')

    def _write_csv(self, f, records: List[Dict[str, Any]]) -> None:
        """Write records as CSV, including hallucination columns only when relevant."""
        base_fieldnames = [
            'source_paper_id',
            'source_title',
            'source_authors',
            'source_year',
            'source_url',
            'ref_paper_id',
            'ref_title',
            'ref_authors_cited',
            'ref_year_cited',
            'ref_url_cited',
            'error_type',
            'error_details',
            'ref_verified_url',
            'ref_title_correct',
            'ref_authors_correct',
            'ref_year_correct',
            'ref_url_correct',
            'ref_venue_correct',
        ]

        fieldnames = base_fieldnames + [
            'hallucination_verdict',
            'hallucination_explanation',
            'hallucination_link',
            'hallucination_found_title',
            'hallucination_found_authors',
            'hallucination_found_year',
        ]

        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction='ignore')
        writer.writeheader()
        for record in records:
            row = dict(record)
            assessment = record.get('hallucination_assessment', {}) or {}
            row['hallucination_verdict'] = assessment.get('verdict', '')
            row['hallucination_explanation'] = assessment.get('explanation', '')
            row['hallucination_link'] = assessment.get('link', '')
            row['hallucination_found_title'] = assessment.get('found_title', '')
            row['hallucination_found_authors'] = assessment.get('found_authors', '')
            row['hallucination_found_year'] = assessment.get('found_year', '')
            writer.writerow(row)

    def _write_text(self, f: IO, records: List[Dict[str, Any]], summary: Dict[str, Any]) -> None:
        """Write a human-readable text report."""
        f.write('REFERENCE CHECK REPORT\n')
        f.write('=' * 70 + '\n')
        f.write(f'References processed: {summary.get("total_references_processed", 0)}\n')
        flagged = summary.get('flagged_records', 0)
        errors = summary.get('total_errors_found', 0)
        warnings = summary.get('total_warnings_found', 0)
        unverified = summary.get('total_unverified_refs', 0)
        if errors:
            f.write(f'Errors:               {errors}\n')
        if warnings:
            f.write(f'Warnings:             {warnings}\n')
        if unverified:
            f.write(f'Unverified:           {unverified}\n')
        if flagged:
            f.write(f'Hallucination flags:  {flagged}\n')
        extraction_failed = summary.get('papers_extraction_failed', 0)
        if extraction_failed:
            f.write(f'Extraction failed:    {extraction_failed} paper(s)\n')
        for entry in summary.get('incomplete_extractions') or []:
            f.write(f"Incomplete list:      {entry['source']}: {' '.join(entry['problems'])}\n")
        f.write('=' * 70 + '\n\n')

        if not records:
            f.write('No issues found.\n')
            return

        for i, record in enumerate(records, 1):
            assessment = record.get('hallucination_assessment', {}) or {}
            verdict = assessment.get('verdict', '')
            error_type = record.get('error_type', 'unknown')
            error_details = record.get('error_details', '')

            if is_extraction_failure_record(record):
                source = record.get('source_title') or record.get('source_paper_id') or record.get('source_url') or '?'
                f.write(f'[{i}] REFERENCE EXTRACTION FAILED: {source}\n')
                f.write(f'    Type:    {error_type}\n')
                if error_details:
                    f.write(f'    Details: {error_details}\n')
                f.write('\n')
                continue

            if verdict == 'LIKELY':
                f.write(f'[{i}] 🚩 LIKELY HALLUCINATED: {record.get("ref_title", "?")}\n')
            else:
                f.write(f'[{i}] {record.get("ref_title", "?")}\n')

            authors = record.get('ref_authors_cited', '')
            year = display_reference_value(record.get('ref_year_cited', ''))
            if authors:
                f.write(f'    Authors: {authors}\n')
            if year:
                f.write(f'    Year:    {year}\n')

            f.write(f'    Type:    {error_type}\n')
            if error_details:
                f.write(f'    Details: {error_details}\n')
            if record.get('unverified_reason') and record['unverified_reason'] != error_details:
                f.write(f'    Kind:    {record["unverified_reason"]}\n')
            for note in record.get('notes') or []:
                f.write(f'    Note:    {note}\n')

            if verdict == 'LIKELY':
                explanation = assessment.get('explanation', '')
                if explanation:
                    f.write(f'    Reason:  {explanation}\n')

            f.write('\n')
