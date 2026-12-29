"""Per-reference research export: outcomes, rows, summaries, files, manifest."""

import csv
import io
import json

import pytest

from refchecker.core import research_export as rx
from refchecker.core.research_export import (
    ResearchExport,
    ResearchRun,
    apply_final_assessment,
    build_reference_row,
    build_summary,
    classify_outcome,
    classify_reference_type,
    redact_config,
    summarize_paper,
)

UNVERIFIED = [{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}]
TRACE_ALL_ANSWERED = {'queried': ['crossref', 'openalex', 'semantic_scholar'], 'failed': []}
TRACE_ONE_FAILED = {
    'queried': ['crossref', 'openalex', 'semantic_scholar'],
    'failed': [{'name': 'semantic_scholar', 'failure_type': 'rate_limited', 'failure_detail': '429'}],
}
MATCH = {
    'title': 'Attention Is All You Need', 'year': 2017, 'venue': 'NeurIPS',
    'authors': [{'name': 'Ashish Vaswani'}, {'name': 'Noam Shazeer'}],
    'externalIds': {'DOI': '10.5555/3295222'}, '_matched_database': 'Semantic Scholar',
    '_verified_by': ['Semantic Scholar', 'CrossRef'],
}
CONTEXT = {
    'paper_id': 'pmcid:PMC1', 'input_spec': 'pmcid:PMC1', 'paper_title': 'Citing paper', 'paper_year': 2024,
    'paper_venue': 'J Test', 'paper_url': 'https://example.org/p', 'extraction_method': 'pmc_jats',
    'strata': {'country': 'NL'},
}


def _ref(**overrides):
    reference = {
        'title': 'Attention is all you need', 'authors': ['Ashish Vaswani', 'Noam Shazeer'], 'year': 2017,
        'venue': 'Advances in Neural Information Processing Systems', 'url': '', 'doi': '',
        'raw_text': 'Vaswani A, Shazeer N. Attention is all you need. NeurIPS 2017.',
    }
    reference.update(overrides)
    return reference


# ---------------------------------------------------------------------------
# Three-state outcome
# ---------------------------------------------------------------------------

def test_outcome_verified_when_a_source_matched():
    assert classify_outcome([], MATCH, 'https://x', TRACE_ALL_ANSWERED) == 'verified'
    assert classify_outcome([{'error_type': 'year', 'error_details': 'x'}], MATCH, None, TRACE_ONE_FAILED) == 'verified'


def test_outcome_not_found_only_when_every_source_answered():
    assert classify_outcome(UNVERIFIED, None, None, TRACE_ALL_ANSWERED) == 'not_found'


def test_outcome_indeterminate_when_a_source_failed():
    assert classify_outcome(UNVERIFIED, None, None, TRACE_ONE_FAILED) == 'indeterminate'


def test_outcome_relaxed_rule_needs_enough_negative_sources():
    assert classify_outcome(UNVERIFIED, None, None, TRACE_ONE_FAILED, min_negative_sources=2) == 'not_found'
    assert classify_outcome(UNVERIFIED, None, None, TRACE_ONE_FAILED, min_negative_sources=3) == 'indeterminate'


def test_outcome_indeterminate_on_processing_or_api_failure():
    assert classify_outcome([{'error_type': 'api_failure'}], None, None, TRACE_ALL_ANSWERED) == 'indeterminate'
    assert classify_outcome([{'error_type': 'processing_failed'}], None, None, None) == 'indeterminate'


def test_outcome_without_trace_falls_back_to_counts_on_the_error():
    counted = dict(UNVERIFIED[0], sources_checked=4, sources_negative=4)
    assert classify_outcome([counted], None, None, None) == 'not_found'
    partial = dict(UNVERIFIED[0], sources_checked=4, sources_negative=2)
    assert classify_outcome([partial], None, None, None) == 'indeterminate'
    assert classify_outcome([partial], None, None, None, min_negative_sources=2) == 'not_found'
    assert classify_outcome(UNVERIFIED, None, None, None) == 'indeterminate'


def test_outcome_not_checked_when_nothing_was_asked():
    assert classify_outcome([], None, None, None) == 'not_checked'
    assert classify_outcome(None, None, 'https://example.org', {'queried': [], 'failed': []}) == 'not_checked'


def test_unverified_marker_overrides_partial_match_data():
    assert classify_outcome(UNVERIFIED, {'title': 'x'}, None, TRACE_ALL_ANSWERED) == 'not_found'


# ---------------------------------------------------------------------------
# Reference type heuristics
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('reference, expected', [
    ({'bibtex_type': 'article', 'title': 'x'}, 'paper'),
    ({'bibtex_type': 'book', 'title': 'x', 'doi': '10.1/x'}, 'book'),
    ({'bibtex_type': 'phdthesis', 'title': 'x'}, 'thesis'),
    ({'bibtex_type': 'misc', 'title': 'x', 'url': 'https://github.com/a/b'}, 'software'),
    ({'jats_publication_type': 'journal', 'title': 'x'}, 'paper'),
    ({'jats_publication_type': 'web', 'title': 'x'}, 'web'),
    ({'title': 'Transmission Control Protocol', 'venue': 'RFC 793'}, 'standard'),
    ({'title': 'On things', 'venue': 'PhD thesis, MIT'}, 'thesis'),
    ({'title': 'Data', 'doi': '10.5281/zenodo.123'}, 'dataset'),
    ({'title': 'numpy', 'url': 'https://pypi.org/project/numpy'}, 'software'),
    ({'title': 'Tech', 'venue': 'Technical Report TR-12'}, 'report'),
    ({'title': 'x', 'url': 'https://arxiv.org/abs/2301.00001'}, 'paper'),
    ({'title': 'x', 'venue': 'Proceedings of ICML'}, 'paper'),
    ({'title': 'x', 'doi': '10.1000/x'}, 'paper'),
    ({'title': 'Deep Learning', 'venue': 'MIT Press'}, 'book'),
    ({'title': '', 'url': 'https://example.org/page'}, 'web'),
    ({'title': 'x', 'authors': ['A B']}, 'paper'),
    ({'title': '', 'raw_text': 'Personal communication'}, 'other'),
])
def test_classify_reference_type(reference, expected):
    assert classify_reference_type(reference) == expected


# ---------------------------------------------------------------------------
# Rows
# ---------------------------------------------------------------------------

def test_row_for_verified_reference_has_match_and_similarity_fields():
    row = build_reference_row(CONTEXT, 3, _ref(), [], 'https://www.semanticscholar.org/paper/abc', MATCH, TRACE_ONE_FAILED)
    assert set(rx.REFERENCE_COLUMNS) <= set(row)
    assert row['outcome'] == 'verified' and row['verdict'] == 'verified' and not row['flagged']
    assert row['matched_source'] == 'Semantic Scholar' and row['matched_id'] == 'doi:10.5555/3295222'
    assert row['matched_authors'] == ['Ashish Vaswani', 'Noam Shazeer'] and row['matched_year'] == 2017
    assert row['verified_by'] == ['Semantic Scholar', 'CrossRef']
    assert row['title_similarity'] >= 0.95 and row['first_author_match'] is True and row['year_delta'] == 0
    assert row['sources_queried'] == ['crossref', 'openalex', 'semantic_scholar']
    assert row['sources_failed'] == [{'name': 'semantic_scholar', 'reason': 'rate_limited'}]
    assert row['n_sources_negative'] == 1  # two answered, one of them is the match
    assert row['reference_type'] == 'paper' and row['academic_like'] is True
    assert row['ref_index'] == 3 and row['stratum_country'] == 'NL' and row['extraction_method'] == 'pmc_jats'
    assert row['deciding_stage'] == 'deterministic' and row['evidence_url'].startswith('https://www.semanticscholar')
    json.dumps(row)  # JSON-safe


def test_row_verdict_reflects_metadata_errors_and_warnings():
    errors = [{'error_type': 'year', 'error_details': 'Year mismatch'}, {'warning_type': 'venue', 'warning_details': 'v'}]
    row = build_reference_row(CONTEXT, 1, _ref(year=2016), errors, None, MATCH, TRACE_ALL_ANSWERED)
    assert row['verdict'] == 'verified_with_errors' and row['year_delta'] == -1
    assert row['error_codes'] == ['year'] and row['warning_codes'] == ['venue']
    assert row['error_details'] == ['Year mismatch', 'v']
    warned = build_reference_row(CONTEXT, 1, _ref(), errors[1:], None, MATCH, TRACE_ALL_ANSWERED)
    assert warned['verdict'] == 'verified_with_warnings'


def test_not_found_is_flagged_and_indeterminate_is_not():
    not_found = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ALL_ANSWERED)
    assert (not_found['outcome'], not_found['flagged'], not_found['flag_basis']) == ('not_found', True, 'not_found')
    assert not_found['matched_title'] == '' and not_found['title_similarity'] is None
    assert not_found['n_sources_negative'] == 3
    unknown = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ONE_FAILED)
    assert (unknown['outcome'], unknown['flagged'], unknown['flag_basis']) == ('indeterminate', False, '')
    relaxed = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ONE_FAILED, min_negative_sources=2)
    assert relaxed['outcome'] == 'not_found' and relaxed['flagged']


def test_unparsed_reference_is_never_checked_or_flagged():
    blank = {'title': '', 'authors': [], 'raw_text': 'Brown P. Something. J Things. 2015.', 'url': '', 'doi': ''}
    row = build_reference_row(CONTEXT, 1, blank, UNVERIFIED, None, None, TRACE_ALL_ANSWERED)
    assert row['outcome'] == 'not_checked' and not row['flagged']
    assert 'unparsed_reference' in row['info_codes']
    never_asked = build_reference_row(CONTEXT, 2, blank, None, None, None, None)
    assert never_asked['outcome'] == 'not_checked'


def test_final_assessment_sets_verdict_stage_and_flag():
    row = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ONE_FAILED)
    entry = {'hallucination_assessment': {'verdict': 'likely', 'explanation': 'No such paper', 'link': 'https://e'}}
    apply_final_assessment(row, entry)
    assert row['flagged'] and row['flag_basis'] == 'hallucination_likely'
    assert row['hallucination_verdict'] == 'LIKELY' and row['deciding_stage'] == 'deterministic'
    assert row['evidence_url'] == 'https://e' and row['outcome'] == 'indeterminate'

    llm_row = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ALL_ANSWERED)
    apply_final_assessment(llm_row, {'hallucination_assessment': {'verdict': 'UNLIKELY', 'web_search': {'found': True}}}, llm_stage=True)
    assert llm_row['deciding_stage'] == 'llm_web_search' and not llm_row['flagged']
    plain = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ALL_ANSWERED)
    apply_final_assessment(plain, {'hallucination_assessment': {'verdict': 'UNCERTAIN'}}, llm_stage=True)
    assert plain['deciding_stage'] == 'llm' and plain['flag_basis'] == 'not_found'


def test_final_assessment_promotes_reference_resolved_by_web_search():
    row = build_reference_row(CONTEXT, 1, _ref(), UNVERIFIED, None, None, TRACE_ALL_ANSWERED)
    entry = {
        'hallucination_assessment': {'verdict': 'UNLIKELY', 'source': 'deep_hallucination_check'},
        '_resolved_unverified_by_hallucination': True, 'ref_verified_url': 'https://real.example/paper',
    }
    apply_final_assessment(row, entry)
    assert row['outcome'] == 'verified' and not row['flagged'] and 'unverified' not in row['error_codes']
    assert row['matched_url'] == 'https://real.example/paper' and row['deciding_stage'] == 'llm_web_search'
    untouched = dict(row)
    apply_final_assessment(row, None)
    assert row == untouched


# ---------------------------------------------------------------------------
# Summaries
# ---------------------------------------------------------------------------

def _paper(spec, venue, year, method, outcomes, status='ok'):
    """outcomes: list of (outcome, academic_like, flagged)."""
    rows = [
        {'input_spec': spec, 'ref_index': i + 1, 'outcome': outcome, 'academic_like': academic, 'flagged': flagged,
         'flag_basis': 'not_found' if flagged else '', 'reference_type': 'paper' if academic else 'web',
         'ref_title': 't', 'error_codes': []}
        for i, (outcome, academic, flagged) in enumerate(outcomes)
    ]
    paper = summarize_paper({'input_spec': spec, 'paper_id': spec, 'status': status, 'paper_venue': venue,
                             'paper_year': year, 'extraction_method': method}, rows)
    return paper, rows


def test_summary_reports_both_denominators_and_flag_thresholds():
    v, nf, ind = ('verified', True, False), ('not_found', True, True), ('indeterminate', True, False)
    web_nf = ('not_found', False, True)
    p1, r1 = _paper('a', 'NeurIPS', 2025, 'pdf_text_regex', [v, v, nf, web_nf, ind])           # 2 flags
    p2, r2 = _paper('b', 'NeurIPS', 2025, 'pdf_text_regex', [nf, nf, nf, nf, v, v])            # 4 flags
    p3, r3 = _paper('c', 'ICLR', 2026, 'pmc_jats', [v, v, v])                                    # 0 flags
    p4, _ = _paper('d', 'ICLR', 2026, '', [], status='failed')
    summary = build_summary([p1, p2, p3, p4], r1 + r2 + r3)
    overall = summary['overall']
    assert overall['papers_total'] == 4 and overall['papers_ok'] == 3 and overall['papers_failed'] == 1
    assert overall['references_all'] == 14 and overall['references_academic_like'] == 13
    assert overall['flagged_all'] == 6 and overall['flagged_academic_like'] == 5
    assert overall['flag_rate_all_references'] == round(6 / 14, 6)
    assert overall['flag_rate_academic_like'] == round(5 / 13, 6)
    assert (overall['papers_with_ge1_flag'], overall['papers_with_ge2_flags'], overall['papers_with_ge4_flags']) == (2, 2, 1)
    assert overall['indeterminate'] == 1 and overall['indeterminate_share'] == round(1 / 14, 6)

    strata = {(entry['venue'], entry['year']): entry for entry in summary['by_venue_year']}
    assert strata[('NeurIPS', '2025')]['flagged_all'] == 6 and strata[('NeurIPS', '2025')]['papers_with_ge4_flags'] == 1
    assert strata[('ICLR', '2026')]['papers_failed'] == 1 and strata[('ICLR', '2026')]['flag_rate_all_references'] == 0
    methods = {entry['extraction_method']: entry['references_all'] for entry in summary['by_extraction_method']}
    assert methods == {'': 0, 'pdf_text_regex': 11, 'pmc_jats': 3}
    assert summary['excluded_or_qualified_references'] == {'indeterminate': 1, 'not_academic_like:web': 1}
    assert summary['flag_basis_counts'] == {'not_found': 6}
    assert p1['n_flagged'] == 2 and p1['n_flagged_academic_like'] == 1 and p1['n_academic_like'] == 4


def test_empty_summary_has_null_rates():
    overall = build_summary([], [])['overall']
    assert overall['references_all'] == 0 and overall['flag_rate_all_references'] is None


# ---------------------------------------------------------------------------
# Files, resume, manifest
# ---------------------------------------------------------------------------

def test_export_writes_incrementally_and_finalizes_tables(tmp_path):
    export = ResearchExport(str(tmp_path / 'out' / 'audit'))
    p1, r1 = _paper('a', 'V', 2025, 'bibtex_file', [('verified', True, False), ('not_found', True, True)])
    r1[0]['ref_authors'] = ['A One', 'B Two']
    export.write_paper(p1, r1)
    # rows are on disk before finalize (a killed run keeps them)
    assert len(rx.read_jsonl(export.references_jsonl)) == 2
    p2, r2 = _paper('b', 'V', 2025, 'bibtex_file', [], status='failed')
    export.write_paper(p2, r2)
    summary = export.finalize()
    assert summary['overall']['references_all'] == 2

    with open(export.references_csv, newline='', encoding='utf-8') as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2 and list(rows[0].keys()) == rx.REFERENCE_COLUMNS
    assert rows[0]['ref_authors'] == 'A One; B Two' and rows[1]['flagged'] == 'true'
    with open(export.papers_csv, newline='', encoding='utf-8') as handle:
        papers = list(csv.DictReader(handle))
    assert [paper['status'] for paper in papers] == ['ok', 'failed']
    assert json.load(open(export.summary_json))['overall']['papers_failed'] == 1
    with open(export.summary_csv, newline='', encoding='utf-8') as handle:
        assert next(csv.DictReader(handle))['venue'] == 'V'


def test_read_jsonl_ignores_a_truncated_last_line(tmp_path):
    path = tmp_path / 'rows.jsonl'
    path.write_text('{"a": 1}\n{"a": 2}\n{"a": 3')
    assert rx.read_jsonl(str(path)) == [{'a': 1}, {'a': 2}]
    assert rx.read_jsonl(str(tmp_path / 'missing.jsonl')) == []


def test_reconcile_drops_rows_of_papers_missing_from_checkpoint(tmp_path):
    export = ResearchExport(str(tmp_path / 'audit'))
    for spec in ('a', 'b', 'c'):
        paper, rows = _paper(spec, 'V', 2025, 'm', [('verified', True, False)] * 2)
        export.write_paper(paper, rows)
    # orphan rows: references written, process killed before the paper row
    export._append(export.references_jsonl, [{'input_spec': 'd', 'ref_index': 1, 'outcome': 'verified'}])
    assert export.reconcile(['a', 'c', 'zzz']) == 2
    papers, rows = export.load()
    assert [paper['input_spec'] for paper in papers] == ['a', 'c']
    assert sorted({row['input_spec'] for row in rows}) == ['a', 'c'] and len(rows) == 4


def test_redact_config_hides_credentials():
    redacted = redact_config({'llm': {'api_key': 'sk-secret', 'model': 'm', 'endpoint': 'https://e'},
                              'semantic_scholar_api_key': '', 'auth_token': 'abc', 'cache_dir': '/c'})
    assert redacted == {'llm': {'api_key': '<set>', 'model': 'm', 'endpoint': 'https://e'},
                        'semantic_scholar_api_key': None, 'auth_token': '<set>', 'cache_dir': '/c'}


def _staged_run(tmp_path, **kwargs):
    run = ResearchRun(export_prefix=str(tmp_path / 'audit'), structured_sources=('pmc_jats',), seed=11,
                      config={'llm': {'provider': 'x', 'model': 'model-a', 'api_key': 'sk-1'}}, **kwargs)
    run.input_specs = ['a', 'b', 'c']
    rows = [build_reference_row(dict(CONTEXT, input_spec='a'), 1, _ref(), UNVERIFIED, None, None, TRACE_ALL_ANSWERED)]
    entry = {'hallucination_assessment': {'verdict': 'LIKELY', 'explanation': 'none'}}
    run.stage_paper(0, {'input_spec': 'a', 'paper_id': 'a', 'status': 'ok', 'paper_title': 'T', 'extraction_method': 'pmc_jats'}, rows, [entry])
    return run, entry


def test_run_completes_papers_and_sets_exit_code(tmp_path):
    stream = io.StringIO()
    run, entry = _staged_run(tmp_path, progress_stream=stream)
    paper = run.complete_paper(0, {'input_spec': 'a', 'paper_id': 'a', 'status': 'ok', 'elapsed_seconds': 1.5}, llm_entries=[entry])
    assert paper['n_references'] == 1 and paper['n_flagged'] == 1 and paper['elapsed_seconds'] == 1.5
    assert paper['paper_title'] == 'T' and paper['completed_at']
    assert run.exit_code() == 0
    stored = rx.read_jsonl(run.export.references_jsonl)[0]
    assert stored['flag_basis'] == 'hallucination_likely' and stored['deciding_stage'] == 'llm'

    failed = run.complete_paper(1, {'input_spec': 'b', 'paper_id': 'b', 'status': 'failed', 'failure_reason': 'boom'})
    empty = run.complete_paper(2, {'input_spec': 'c', 'paper_id': 'c', 'status': 'ok'})
    assert failed['status'] == 'failed' and empty['status'] == 'extraction_failed'
    assert (run.papers_done, run.papers_failed, run.papers_no_references, run.references_done) == (3, 1, 1, 1)
    assert run.exit_code() == 2

    run.report_progress(3, 4)
    line = stream.getvalue()
    assert line.startswith('[refchecker] 3/4 papers  failed=1 no_refs=1 refs=1/1 ') and ' eta ' not in line


def test_resume_restores_each_counter_into_its_own_bucket(tmp_path):
    """A resumed run's progress keeps failed and no-references papers apart."""
    from types import SimpleNamespace
    run, entry = _staged_run(tmp_path)
    run.complete_paper(0, {'input_spec': 'a', 'paper_id': 'a', 'status': 'ok'}, llm_entries=[entry])
    run.complete_paper(1, {'input_spec': 'b', 'paper_id': 'b', 'status': 'failed', 'failure_reason': 'boom'})
    run.complete_paper(2, {'input_spec': 'c', 'paper_id': 'c', 'status': 'ok'})  # no references

    stream, seen = io.StringIO(), []
    resumed = ResearchRun(export_prefix=str(tmp_path / 'audit'), structured_sources=('pmc_jats',),
                          progress_stream=stream, progress_callback=seen.append)
    # The bulk checkpoint marks both the failed and the empty paper fatal_error.
    checkpoint = [SimpleNamespace(input_spec='a', fatal_error=False, references_processed=1),
                  SimpleNamespace(input_spec='b', fatal_error=True, references_processed=0),
                  SimpleNamespace(input_spec='c', fatal_error=True, references_processed=0)]
    resumed.restore_counters(checkpoint)
    assert (resumed.resumed_papers, resumed.resumed_failed, resumed.resumed_no_references,
            resumed.resumed_references) == (3, 1, 1, 1)
    resumed.report_progress(3, 5)
    assert stream.getvalue().startswith('[refchecker] 3/5 papers  failed=1 no_refs=1 refs=1/1')
    assert seen[-1]['failed'] == 1 and seen[-1]['no_references'] == 1 and seen[-1]['references'] == 1

    # Without an export, the checkpoint is all there is.
    bare = ResearchRun(export_prefix=None)
    bare.restore_counters(checkpoint)
    assert (bare.resumed_failed, bare.resumed_no_references, bare.resumed_references) == (2, 0, 1)


def test_time_left_follows_the_references_of_the_last_minutes():
    from refchecker.core.run_progress import RunProgress
    now = [0.0]
    progress = RunProgress(clock=lambda: now[0])
    # Earlier sessions: one paper of 100 references, and 40 of the 100 of another.
    progress.restore({'a': 100}, {'b': (40, 100)})
    assert (progress.done, progress.known, progress.eta_seconds(4)) == (140, 200, None)
    progress.open_paper('b', 100, reused=40)
    for _ in range(19):
        now[0] += 3
        progress.add('b')
    assert progress.eta_seconds(4) is None      # too few to go by
    now[0] += 3
    progress.add('b')
    # 40 left in b and two unread papers of 100 on average, at 3 s each.
    assert progress.eta_seconds(4) == 240 * 3
    # Results at hand are progress too, but a session that only had those gives no time.
    fresh = RunProgress(clock=lambda: now[0])
    fresh.open_paper('a', 50)
    fresh.add('a', 30, looked_up=False)
    now[0] += 1
    assert fresh.done == 30 and fresh.eta_seconds(1) is None
    # Ten times slower for longer than the window: the old speed no longer counts.
    for _ in range(25):
        now[0] += 30
        progress.add('b')
    assert progress.eta_seconds(4) == pytest.approx(215 * 30, rel=0.06)
    # Nothing at all for that long: no time is made up.
    now[0] += 700
    assert progress.eta_seconds(4) is None
    # The list turned out different on resume: nothing is reused, nothing counted twice.
    progress.open_paper('b', 90)
    assert (progress.done, progress.known) == (100, 190)


def test_manifest_records_config_without_secrets_and_keeps_sessions(tmp_path):
    run, _ = _staged_run(tmp_path, min_negative_sources=2)
    run.complete_paper(0, {'input_spec': 'a', 'paper_id': 'a', 'status': 'ok'})
    run.write_manifest('running')
    summary = run.export.finalize()
    run.write_manifest('completed', summary=summary, exit_code=0)
    manifest = json.load(open(run.export.manifest_json))
    assert manifest['status'] == 'completed' and manifest['tool'] == 'refchecker' and manifest['tool_version']
    assert manifest['seed'] == 11 and manifest['input_count'] == 3 and len(manifest['input_list_sha256']) == 64
    assert manifest['structured_sources'] == ['pmc_jats']
    assert manifest['thresholds']['not_found_min_negative_sources'] == 2
    assert manifest['thresholds']['not_found_rule'].startswith('relaxed')
    assert manifest['model_ids']['extraction'] == 'model-a' and manifest['llm_calls_possible'] is True
    assert manifest['config']['llm']['api_key'] == '<set>' and 'sk-1' not in json.dumps(manifest)
    assert manifest['counts']['references_all'] == 1
    assert len(manifest['sessions']) == 1 and manifest['sessions'][0]['exit_code'] == 0
    assert manifest['sessions'][0]['ended_at']

    # a later session (resume) appends instead of overwriting history
    resumed = ResearchRun(export_prefix=str(tmp_path / 'audit'), no_llm=True)
    resumed.started_at = '2099-01-01T00:00:00Z'
    resumed.write_manifest('interrupted', exit_code=130)
    manifest = json.load(open(run.export.manifest_json))
    assert [session['status'] for session in manifest['sessions']] == ['completed', 'interrupted']
    assert manifest['deterministic_no_llm'] is True and manifest['model_ids'] == {'extraction': None, 'hallucination': None}
    assert manifest['first_started_at'] == run.started_at
    assert manifest['thresholds']['not_found_rule'].startswith('strict')


def test_run_without_export_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    run = ResearchRun(export_prefix=None)
    run.complete_paper(0, {'input_spec': 'a', 'status': 'failed'})
    run.write_manifest('completed')
    assert run.checkpoint_path is None and run.exit_code() == 0  # no export: the caller decides
    assert list(tmp_path.iterdir()) == []


def test_trace_memo_serves_cache_hits():
    run = ResearchRun()
    run.remember_trace(('t', 'a'), TRACE_ONE_FAILED)
    run.remember_trace(('t', 'a'), TRACE_ALL_ANSWERED)  # first trace wins
    assert run.recall_trace(('t', 'a')) is TRACE_ONE_FAILED
    assert run.recall_trace(None) is None and run.recall_trace(('other',)) is None


def test_match_source_and_id_are_inferred_for_results_without_a_source_stamp():
    batch = {'title': 'Attention Is All You Need', 'paperId': 'abc', 'authors': [{'name': 'Ashish Vaswani'}], 'year': 2017}
    row = build_reference_row(CONTEXT, 1, _ref(), [], 'https://www.semanticscholar.org/paper/abc', batch,
                              {'queried': ['semantic_scholar_batch'], 'failed': []})
    assert row['matched_source'] == 'Semantic Scholar' and row['matched_id'] == 's2:abc'
    assert row['sources_queried'] == ['semantic_scholar_batch'] and row['n_sources_negative'] == 0
    crossref = build_reference_row(CONTEXT, 1, _ref(), [], 'https://doi.org/10.1000/Xy.1', {'title': 'T'}, TRACE_ALL_ANSWERED)
    assert crossref['matched_source'] == 'DOI' and crossref['matched_id'] == 'doi:10.1000/Xy.1'
    plain_doi = build_reference_row(CONTEXT, 1, _ref(), [], None, {'title': 'T', 'doi': '10.1/z'}, TRACE_ALL_ANSWERED)
    assert plain_doi['matched_id'] == 'doi:10.1/z' and plain_doi['matched_source'] == ''


def test_manifest_marks_sessions_that_never_finished_as_aborted(tmp_path):
    killed = ResearchRun(export_prefix=str(tmp_path / 'audit'))
    killed.write_manifest('running')
    resumed = ResearchRun(export_prefix=str(tmp_path / 'audit'))
    resumed.write_manifest('running')
    resumed.write_manifest('completed', exit_code=0)
    sessions = json.load(open(resumed.export.manifest_json))['sessions']
    assert [session['status'] for session in sessions] == ['aborted', 'completed']
    assert sessions[0]['session_id'] != sessions[1]['session_id']


def _ok_paper(spec):
    return {'paper_id': spec, 'input_spec': spec, 'status': 'ok', 'failure_reason': ''}


def test_running_manifest_is_refreshed_so_a_killed_session_keeps_its_counts(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(rx.time, 'perf_counter', lambda: clock[0])
    run = ResearchRun(export_prefix=str(tmp_path / 'audit'))
    run.write_manifest('running')
    run.complete_paper(0, _ok_paper('doi:10.1/a'))
    # Within the refresh interval the manifest is left alone.
    session = json.load(open(run.export.manifest_json))['sessions'][0]
    assert session['papers_processed_this_session'] == 0
    clock[0] += rx.MANIFEST_REFRESH_SECONDS
    run.complete_paper(1, _ok_paper('doi:10.1/b'))
    session = json.load(open(run.export.manifest_json))['sessions'][0]
    assert session['status'] == 'running' and session['papers_processed_this_session'] == 2
    assert session['updated_at'] and session['ended_at'] is None


def test_resume_fills_in_what_an_aborted_session_did_from_the_checkpoint(tmp_path):
    # A manifest written before the running refresh: the killed session says 0.
    killed = ResearchRun(export_prefix=str(tmp_path / 'audit'))
    killed.resumed_papers = 10
    killed.write_manifest('running')
    resumed = ResearchRun(export_prefix=str(tmp_path / 'audit'))
    resumed.resumed_papers = 4335
    resumed.write_manifest('running')
    sessions = json.load(open(resumed.export.manifest_json))['sessions']
    assert sessions[0]['status'] == 'aborted'
    assert sessions[0]['papers_processed_this_session'] == 4325
    assert sessions[0]['papers_processed_from_checkpoint'] is True
    assert sessions[1]['papers_resumed_from_checkpoint'] == 4335
