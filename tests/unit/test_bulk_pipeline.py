from io import BytesIO
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from refchecker.core.bulk_pipeline import (
    BulkPaperResult,
    BulkLLMExtractionBatcher,
    BulkProgressReporter,
    BulkVerificationCache,
    _finalize_hallucination_on_result,
    extract_bibliography_bulk,
    parse_references_bulk,
)


class _EmptyExtractionBatcher:
    def extract_references(self, checker, bibliography_text):
        return []


class _RecordingExtractionBatcher:
    def __init__(self, references=None):
        self.calls = []
        self.references = references or [{'title': 'LLM Extracted'}]

    def extract_references(self, checker, bibliography_text):
        self.calls.append(bibliography_text)
        return self.references


class _DiagnosticChecker:
    def __init__(self, llm_extractor=True):
        self.fatal_error = False
        self.fatal_error_message = None
        self.llm_extractor = object() if llm_extractor else None
        self.used_regex_extraction = False

    def _parse_biblatex_references(self, bibliography_text):
        return []

    def _parse_bibtex_references(self, bibliography_text):
        return []

    def _parse_standard_acm_natbib_references(self, bibliography_text):
        return []


def test_bulk_sends_one_reference_list_per_request_through_the_shared_extractor():
    from refchecker.core.refchecker import ArxivReferenceChecker
    from refchecker.llm.base import ReferenceExtractor
    from refchecker.llm.providers import OpenAIProvider

    class _Provider(OpenAIProvider):
        prompts = []

        def is_available(self):
            return True

        def _call_llm(self, prompt):
            self.prompts.append(prompt)
            return 'A Roe*et al.#Example paper one#Example Journal#2024#https://one.example'

    checker = ArxivReferenceChecker.__new__(ArxivReferenceChecker)
    checker.llm_extractor = ReferenceExtractor(_Provider({'api_key': 'test-key'}))
    text = 'Roe A, et al. Example paper one. Example Journal. 2024.'
    alone = checker.parse_references(text)
    assert alone[0]['title'] == 'Example paper one'
    bulk = [BulkLLMExtractionBatcher().extract_references(checker, text) for _ in range(2)]
    assert bulk == [alone] * 2
    assert len(set(_Provider.prompts)) == 1


def test_parse_references_bulk_records_zero_reference_diagnostic():
    checker = _DiagnosticChecker(llm_extractor=True)
    bibliography_text = 'References\nSmith, Jane. A Paper That Should Be Extracted. Test Venue, 2024.'

    references = parse_references_bulk(checker, bibliography_text, _EmptyExtractionBatcher())

    assert references == []
    assert checker.fatal_error is True
    assert 'Reference extraction produced zero references using LLM extraction' in checker.fatal_error_message
    assert 'bibliography_text_chars=' in checker.fatal_error_message


def test_parse_references_bulk_uses_llm_before_structured_parsers():
    checker = _DiagnosticChecker(llm_extractor=True)
    bibliography_text = (
        'References\n'
        '[1] Jane Smith and John Doe. A structured-looking paper. Test Venue, 2024.\n'
    )
    batcher = _RecordingExtractionBatcher()

    references = parse_references_bulk(checker, bibliography_text, batcher)

    assert references == [{'title': 'LLM Extracted'}]
    assert batcher.calls == [bibliography_text]
    assert checker.used_regex_extraction is False


def test_parse_references_bulk_records_missing_llm_diagnostic():
    checker = _DiagnosticChecker(llm_extractor=False)
    bibliography_text = 'References\nSmith, Jane. A Paper That Should Be Extracted. Test Venue, 2024.'

    references = parse_references_bulk(checker, bibliography_text, _EmptyExtractionBatcher())

    assert references == []
    assert checker.fatal_error is True
    assert 'configure an LLM provider (--llm-provider)' in checker.fatal_error_message


def test_extract_bibliography_bulk_records_missing_section_diagnostic():
    checker = _DiagnosticChecker(llm_extractor=True)
    checker.download_pdf = lambda paper: BytesIO(b'not a real pdf')
    checker.extract_text_from_pdf = lambda pdf_content: 'This paper text has no references heading.'
    checker.find_bibliography_section = lambda text: None
    checker._get_source_paper_url = lambda paper: 'https://openreview.net/forum?id=missingbib'
    paper = SimpleNamespace(get_short_id=lambda: 'missingbib', title='Missing Bibliography')

    references = extract_bibliography_bulk(checker, paper, debug_mode=True, extraction_batcher=_EmptyExtractionBatcher())

    assert references == []
    assert checker.fatal_error is True
    assert 'Could not locate a bibliography/references section' in checker.fatal_error_message
    assert 'paper_id=missingbib' in checker.fatal_error_message


def test_bulk_progress_reporter_prints_timestamped_completion(capsys):
    reporter = BulkProgressReporter(total_papers=3)

    reporter.report(
        SimpleNamespace(
            index=0,
            title='Example Paper',
            paper_id='paper-1',
            input_spec='paper-1',
            source_url='https://example.com/paper-1',
            elapsed_seconds=42.5,
            references_processed=10,
            total_errors_found=2,
            total_warnings_found=1,
            total_info_found=0,
            total_unverified_refs=3,
            errors=[],
            extraction_problems=['1 of 4 parts of the reference list could not be read.'],
            repeated_references=[{'number': 9, 'repeats': 2, 'title': 'Imaginary shunts'}],
        )
    )

    output = capsys.readouterr().out.strip()
    assert 'Reference extraction: 1 of 4 parts' in output
    assert '1/3' in output
    assert 'paper-1' in output
    assert 'refs=10' in output
    assert 'errors=2' in output
    assert 'Totals: refs=10' in output
    assert 'Reference 9 lists the same work as reference 2: Imaginary shunts' in output


def test_verification_cache_hit_and_miss():
    cache = BulkVerificationCache()

    ref_a = {'title': 'Attention Is All You Need', 'authors': ['Ashish Vaswani'], 'year': '2017'}
    ref_b = {'title': 'Deep Residual Learning for Image Recognition', 'authors': ['Kaiming He'], 'year': '2016'}

    # First lookup is a miss
    assert cache.get(ref_a) is None
    assert cache.misses == 1
    assert cache.hits == 0

    # Store result
    result_a = ([{'error_type': 'year', 'error_details': 'off by one'}], 'https://arxiv.org/abs/1706.03762', {'title': 'Attention Is All You Need'})
    cache.put(ref_a, result_a)
    assert cache.size == 1

    # Second lookup is a hit
    cached = cache.get(ref_a)
    assert cached is result_a
    assert cache.hits == 1
    assert cache.misses == 1

    # Different reference is a miss
    assert cache.get(ref_b) is None


def test_verification_cache_variant_lookups():
    cache = BulkVerificationCache()

    ref_a = {'title': 'Attention Is All You Need', 'authors': ['Ashish Vaswani'], 'year': '2017'}
    result_a = ([{'error_type': 'year', 'error_details': 'off by one'}], 'https://arxiv.org/abs/1706.03762', {'title': 'Attention Is All You Need'})
    cache.put(ref_a, result_a)

    # Same title from different paper (slightly different author format) still hits
    # because last name 'Vaswani' normalizes the same way
    ref_a_variant = {'title': 'Attention Is All You Need', 'authors': ['A. Vaswani'], 'year': '2017'}
    assert cache.get(ref_a_variant) is result_a

    # Truly different first author last name is a miss
    ref_a_diff_author = {'title': 'Attention Is All You Need', 'authors': ['Noam Shazeer'], 'year': '2017'}
    assert cache.get(ref_a_diff_author) is None

    # But exact same normalized key hits
    ref_a_exact = {'title': '  attention is all you need  ', 'authors': ['Ashish Vaswani'], 'year': '2017'}
    assert cache.get(ref_a_exact) is result_a

    # A citation with another venue, DOI or author list gets its own comparison
    for field, value in (('venue', 'Imaginary Letters'), ('doi', '10.5555/other'), ('authors', ['Ashish Vaswani', 'Ann Roe'])):
        assert cache.get({**ref_a, field: value}) is None and not cache.holds({**ref_a, field: value})


@pytest.mark.parametrize('first,second,shared', [
    ('Roe A', 'Doe A', False), ('Ann Roe', 'Bob Roe', False), ('Roe, Ann', 'Roe, Bob', False), ('Roe JA', 'Doe JA', False),
    ('Ann Roe', 'A. Roe', True), ('J. A. Roe', 'Jo Ann Roe', True),
])
def test_a_verdict_is_not_reused_for_other_people(first, second, shared):
    """An author error (or none) of one citation must not reach another that names someone else."""
    cache, verdict = BulkVerificationCache(), ([], 'https://doi.org/10.5555/a', {})
    cite = lambda name: {'title': 'Imaginary shunts in a fictional cohort', 'authors': [name], 'year': 2020, 'doi': '10.5555/a'}  # noqa: E731
    cache.put(cite(first), verdict)
    assert (cache.get(cite(second)) is verdict) is shared


def test_verification_cache_skips_short_titles():
    cache = BulkVerificationCache()
    ref = {'title': 'Short', 'authors': ['A'], 'year': '2020'}
    cache.put(ref, 'should_not_store')
    assert cache.size == 0
    assert cache.get(ref) is None


def test_bulk_finalize_rechecks_against_llm_returned_match():
    reference = {
        'title': 'Membership inference attacks against language models via neighbourhood comparison',
        'authors': ['Justus Mattern', 'Fatemehsadat Mireshghallah'],
        'year': 2023,
        'venue': 'Findings of the Association for Computational Linguistics: ACL 2023',
    }
    error_entry = {
        'ref_title': reference['title'],
        'original_reference': reference,
        '_original_errors': [{'error_type': 'author', 'error_details': 'Wrong database match'}],
    }
    result = BulkPaperResult(
        index=0,
        input_spec='fixture://paper',
        paper_id='paper',
        title='Paper',
        source_url='fixture://paper',
        elapsed_seconds=1.0,
        references_processed=1,
        total_errors_found=1,
        total_warnings_found=0,
        total_info_found=0,
        total_unverified_refs=0,
        total_arxiv_refs=0,
        total_non_arxiv_refs=1,
        total_other_refs=0,
        papers_with_errors=1,
        papers_with_warnings=0,
        papers_with_info=0,
        errors=[error_entry],
    )
    assessment = {
        'verdict': 'LIKELY',
        'explanation': 'The checker matched a different paper, but search found this citation.',
        'link': 'https://aclanthology.org/2023.findings-acl.719/',
        'found_title': 'Membership Inference Attacks against Language Models via Neighbourhood Comparison',
        'found_authors': 'Justus Mattern, Fatemehsadat Mireshghallah',
        'found_venue': 'Findings of the Association for Computational Linguistics: ACL 2023',
        'found_year': '2023',
    }
    future = SimpleNamespace(result=lambda timeout=None: assessment)
    checker = SimpleNamespace(
        verify_reference_standard=MagicMock(return_value=(
            None,
            'https://aclanthology.org/2023.findings-acl.719/',
            {
                'title': 'Membership Inference Attacks against Language Models via Neighbourhood Comparison',
                'authors': [{'name': 'Justus Mattern'}, {'name': 'Fatemehsadat Mireshghallah'}],
                'venue': 'Findings of the Association for Computational Linguistics: ACL 2023',
                'year': 2023,
            },
        ))
    )

    _finalize_hallucination_on_result(result, [(checker, error_entry, future)])

    checker.verify_reference_standard.assert_not_called()
    assert result.errors[0]['hallucination_assessment']['verdict'] == 'UNLIKELY'
    assert result.errors[0]['hallucination_assessment']['original_verdict'] == 'LIKELY'
    assert result.errors[0]['matched_database'] == 'LLM search'


def test_bulk_finalize_removes_unverified_entry_resolved_by_llm_url():
    reference = {
        'title': 'Success and scientific realism: considerations from the philosophy of simulation',
        'authors': ['Eric Winsberg', 'Ali Mirza'],
        'year': 2017,
        'venue': 'The Routledge Handbook of Scientific Realism',
    }
    error_entry = {
        'ref_title': reference['title'],
        'original_reference': reference,
        '_original_errors': [
            {
                'error_type': 'unverified',
                'error_details': 'Paper not found by any checker',
            }
        ],
    }
    result = BulkPaperResult(
        index=0,
        input_spec='fixture://paper',
        paper_id='paper',
        title='Paper',
        source_url='fixture://paper',
        elapsed_seconds=1.0,
        references_processed=1,
        total_errors_found=0,
        total_warnings_found=0,
        total_info_found=0,
        total_unverified_refs=1,
        total_arxiv_refs=0,
        total_non_arxiv_refs=1,
        total_other_refs=0,
        papers_with_errors=0,
        papers_with_warnings=0,
        papers_with_info=0,
        errors=[error_entry],
    )
    assessment = {
        'verdict': 'UNLIKELY',
        'explanation': 'The cited book chapter exists.',
        'link': 'https://www.routledge.com/The-Routledge-Handbook-of-Scientific-Realism/Saatsi/p/book/9780367572556',
    }
    future = SimpleNamespace(result=lambda timeout=None: assessment)
    checker = SimpleNamespace(verify_reference_standard=MagicMock(return_value=(None, None, None)))

    _finalize_hallucination_on_result(result, [(checker, error_entry, future)])

    assert result.total_unverified_refs == 0
    assert result.errors == []