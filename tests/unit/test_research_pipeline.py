"""Research mode through the shared bulk pipeline (no network).

Structured papers are verified by the same bulk code path as PDF/LaTeX
papers; only reference extraction and the per-reference lookup are stubbed.
"""

import csv
import json
from types import SimpleNamespace

import pytest

from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
from refchecker.core import bulk_pipeline, corpus
from refchecker.core import research_export as rx
from refchecker.core.bulk_pipeline import _parse_unstructured_references, run_bulk_paper_check
from refchecker.core.place_check import PLACE_COLUMNS
from refchecker.core.corpus import SourceUnavailable, StructuredPaper, StructuredResult
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.core.research_export import ResearchRun

ANSWERED = {'queried': ['crossref', 'openalex', 'semantic_scholar'], 'failed': []}
THROTTLED = {'queried': ['crossref', 'openalex', 'semantic_scholar'],
             'failed': [{'name': 'semantic_scholar', 'failure_type': 'rate_limited', 'failure_detail': '429'}]}


def _reference(title, **extra):
    reference = {'title': title, 'authors': ['Ann Author', 'Bob Writer'], 'year': 2020, 'venue': 'Journal of Tests',
                 'journal': 'Journal of Tests', 'url': '', 'doi': '', 'type': 'non-arxiv',
                 'raw_text': f'Author A, Writer B. {title}. Journal of Tests. 2020.', 'jats_publication_type': 'journal'}
    reference.update(extra)
    return reference


PAPERS = {
    'pmcid:PMC1': [
        _reference('A real paper about cells'), _reference('A fabricated paper nobody wrote'),
        _reference('A paper the throttled source might know'), _reference('A real paper shared by both'),
        {'title': '', 'authors': [], 'year': 2015, 'venue': '', 'journal': '', 'url': '', 'doi': '', 'type': 'other',
         'raw_text': 'Personal communication.', 'jats_publication_type': ''},
    ],
    'pmcid:PMC2': [_reference('A real paper shared by both'), _reference('A real paper about genes')],
    'pmcid:PMC3': [_reference('A real paper about proteins')],
}


@pytest.fixture
def pipeline(monkeypatch, tmp_path):
    """A root checker wired to stub extraction and lookup; returns helpers."""
    monkeypatch.chdir(tmp_path)
    state = SimpleNamespace(fetched=[], verified=[], down={'doi:10.1000/down'})

    def fake_fetch(spec_type, identifier, sources=(), session=None):
        spec = corpus.canonical_spec(spec_type, identifier)
        state.fetched.append(spec)
        if spec in state.down:
            raise SourceUnavailable('api.crossref.org: HTTP 503')
        if spec == 'doi:10.1000/throttled':
            raise SourceUnavailable('api.crossref.org: HTTP 429 after 6 attempt(s)', rate_limited=True)
        if spec == 'doi:10.1000/erratum':
            raise corpus.NoReferencesExpected(f'{spec} is registered as type "erratum": no references')
        if spec not in PAPERS:
            raise LookupError(f'No structured reference list available for {spec}: not in PubMed Central')
        paper = StructuredPaper(spec, title=f'Paper {identifier}', authors=['Citing Author'], year=2024,
                                venue='Citing Journal', canonical_url=f'https://pmc.example/{identifier}', pmcid=identifier)
        return StructuredResult(paper, [dict(ref) for ref in PAPERS[spec]], 'pmc_jats', ['note one'])

    def fake_verify(self, source_paper, reference):
        title = reference['title']
        state.verified.append(title)
        if 'fabricated' in title:
            reference['_source_trace'] = ANSWERED
            return ([{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}], None, None)
        if 'throttled' in title:
            reference['_source_trace'] = THROTTLED
            return ([{'error_type': 'unverified', 'error_details': 'Reference could not be verified'}], None, None)
        reference['_source_trace'] = ANSWERED
        match = {'title': title, 'year': 2020, 'venue': 'Journal of Tests',
                 'authors': [{'name': 'Ann Author'}, {'name': 'Bob Writer'}],
                 'externalIds': {'DOI': '10.1000/' + title.split()[-1]}, '_matched_database': 'CrossRef'}
        return ([], 'https://doi.org/10.1000/' + title.split()[-1], match)

    monkeypatch.setattr(corpus, 'fetch_structured_paper', fake_fetch)
    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', fake_verify)
    monkeypatch.setattr(ArxivReferenceChecker, 'batch_prefetch_arxiv_references', lambda self, bibliography: None)
    monkeypatch.setattr(bulk_pipeline, '_batch_prefetch_ss_metadata', lambda *args, **kwargs: None)

    def run(specs, **options):
        root = ArxivReferenceChecker(llm_config={'disabled': True}, enable_parallel=False)
        root.research_run = ResearchRun(export_prefix=str(tmp_path / 'audit'), structured_sources=('pmc_jats',),
                                        no_llm=True, **options)
        run_bulk_paper_check(root, specs)
        export = root.research_run.export
        papers, rows = export.load()
        return SimpleNamespace(run=root.research_run, export=export, papers={p['input_spec']: p for p in papers}, rows=rows)

    state.run = run
    return state


SPECS = ['pmcid:PMC1', 'pmcid:PMC2', 'doi:10.1000/missing', 'doi:10.1000/down', 'pmcid:PMC3']


def test_structured_papers_produce_one_row_per_reference(pipeline, tmp_path):
    result = pipeline.run(SPECS)
    assert set(result.papers) == set(SPECS)
    by_paper = {}
    for row in result.rows:
        by_paper.setdefault(row['input_spec'], []).append(row)
    assert {spec: len(rows) for spec, rows in by_paper.items()} == {'pmcid:PMC1': 5, 'pmcid:PMC2': 2, 'pmcid:PMC3': 1}

    rows = sorted(by_paper['pmcid:PMC1'], key=lambda row: row['ref_index'])
    assert [row['outcome'] for row in rows] == ['verified', 'not_found', 'indeterminate', 'verified', 'not_checked']
    assert [row['flagged'] for row in rows] == [False, True, False, False, False]
    assert rows[1]['flag_basis'] in ('not_found', 'hallucination_likely')
    assert rows[2]['sources_failed'] == [{'name': 'semantic_scholar', 'reason': 'rate_limited'}]
    assert rows[0]['matched_source'] == 'CrossRef' and rows[0]['matched_id'] == 'doi:10.1000/cells'
    assert rows[0]['extraction_method'] == 'pmc_jats' and rows[0]['paper_title'] == 'Paper PMC1'
    assert rows[0]['paper_year'] == 2024 and rows[0]['paper_venue'] == 'Citing Journal'
    assert rows[4]['info_codes'] == ['unparsed_reference'] and rows[4]['sources_queried'] == []
    # the unparsed citation string was never sent to the sources
    assert '' not in pipeline.verified

    paper = result.papers['pmcid:PMC1']
    assert paper['status'] == 'ok'
    assert paper['extraction_notes'] == 'note one; 1 untagged citation strings could not be parsed and are reported as not_checked'
    assert paper['n_low_confidence'] == 0 and rows[0]['extraction_confidence'] == 'normal'
    assert (paper['n_references'], paper['n_verified'], paper['n_not_found'], paper['n_indeterminate'],
            paper['n_not_checked'], paper['n_flagged']) == (5, 2, 1, 1, 1, 1)

    missing, down = result.papers['doi:10.1000/missing'], result.papers['doi:10.1000/down']
    # "no reference list" uses the status shared with the classic reports
    assert missing['status'] == 'extraction_failed' and missing['failure_reason'].startswith('no_structured_references:')
    assert missing['extraction_method'] == 'structured source'
    assert down['status'] == 'failed' and down['failure_reason'].startswith('source_unavailable:')
    assert result.run.exit_code() == 2

    summary = json.load(open(result.export.summary_json))
    assert summary['overall']['papers_ok'] == 3 and summary['overall']['papers_failed'] == 1
    assert summary['overall']['papers_no_references'] == 1
    assert summary['overall']['references_all'] == 8 and summary['overall']['flagged_all'] == 1
    manifest = json.load(open(result.export.manifest_json))
    assert manifest['status'] == 'completed' and manifest['input_count'] == 5 and manifest['deterministic_no_llm']
    assert manifest['counts']['references_all'] == 8 and manifest['sessions'][-1]['exit_code'] == 2
    for name in ('references.csv', 'papers.csv', 'summary.csv', 'checkpoint.jsonl'):
        assert (tmp_path / f'audit.{name}').exists()


def test_reference_verified_in_another_paper_keeps_its_source_trace(pipeline):
    result = pipeline.run(['pmcid:PMC1', 'pmcid:PMC2'])
    shared = [row for row in result.rows if row['ref_title'] == 'A real paper shared by both']
    assert len(shared) == 2 and all(row['outcome'] == 'verified' for row in shared)
    assert all(row['sources_queried'] == ANSWERED['queried'] for row in shared)
    assert sorted(row['from_cache'] for row in shared) == [False, True] or pipeline.verified.count('A real paper shared by both') == 2


def test_killed_run_resumes_without_duplicates_or_gaps(pipeline):
    first = pipeline.run(SPECS)
    reference_snapshot = sorted((row['input_spec'], row['ref_index'], row['outcome']) for row in first.rows)

    # Simulate a kill after PMC3's rows hit disk but before its checkpoint entry,
    # and with PMC2 never started.
    checkpoint = first.export.checkpoint_jsonl
    kept = [line for line in open(checkpoint, encoding='utf-8') if json.loads(line)['input_spec'] not in ('pmcid:PMC3', 'pmcid:PMC2')]
    open(checkpoint, 'w', encoding='utf-8').writelines(kept)
    papers = [paper for paper in rx.read_jsonl(first.export.papers_jsonl) if paper['input_spec'] != 'pmcid:PMC2']
    rows = [row for row in rx.read_jsonl(first.export.references_jsonl) if row['input_spec'] != 'pmcid:PMC2']
    first.export._rewrite(first.export.papers_jsonl, papers)
    first.export._rewrite(first.export.references_jsonl, rows)
    with open(first.export.references_jsonl, 'a', encoding='utf-8') as handle:
        handle.write('{"input_spec": "pmcid:PMC2", "ref_index": 1, "outco')  # torn write

    pipeline.fetched.clear()
    second = pipeline.run(SPECS)
    assert sorted(pipeline.fetched) == ['pmcid:PMC2', 'pmcid:PMC3']  # finished and failed papers are not redone
    assert second.run.resumed_papers == 3
    assert sorted((row['input_spec'], row['ref_index'], row['outcome']) for row in second.rows) == reference_snapshot
    keys = [(row['input_spec'], row['ref_index']) for row in second.rows]
    assert len(keys) == len(set(keys)) == 8
    assert len(rx.read_jsonl(second.export.papers_jsonl)) == 5
    manifest = json.load(open(second.export.manifest_json))
    assert len(manifest['sessions']) == 2 and manifest['sessions'][-1]['papers_resumed_from_checkpoint'] == 3
    assert manifest['counts']['references_all'] == 8

    # A third identical invocation is a no-op that regenerates the tables.
    pipeline.fetched.clear()
    third = pipeline.run(SPECS)
    assert pipeline.fetched == [] and len(third.rows) == 8


def test_retry_failed_reruns_only_failed_papers(pipeline):
    pipeline.run(SPECS)
    pipeline.fetched.clear()
    pipeline.down.clear()
    PAPERS['doi:10.1000/down'] = [_reference('A real paper about recovery')]
    try:
        result = pipeline.run(SPECS, retry_failed=True)
    finally:
        del PAPERS['doi:10.1000/down']
    assert sorted(pipeline.fetched) == ['doi:10.1000/down', 'doi:10.1000/missing']
    assert result.papers['doi:10.1000/down']['status'] == 'ok'
    assert result.papers['doi:10.1000/missing']['status'] == 'extraction_failed'
    assert len(result.papers) == 5 and len(result.rows) == 9
    assert len(rx.read_jsonl(result.export.papers_jsonl)) == 5


def test_relaxed_not_found_rule_applies_to_rows(pipeline):
    result = pipeline.run(['pmcid:PMC1'], min_negative_sources=2)
    throttled = next(row for row in result.rows if 'throttled' in row['ref_title'])
    assert throttled['outcome'] == 'not_found' and throttled['flagged']


def test_structured_sources_none_fails_identifier_papers_clearly(pipeline, tmp_path):
    root = ArxivReferenceChecker(llm_config={'disabled': True}, enable_parallel=False)
    root.research_run = ResearchRun(export_prefix=str(tmp_path / 'off'), structured_sources=(), no_llm=True)
    run_bulk_paper_check(root, ['pmcid:PMC1'])
    papers, rows = root.research_run.export.load()
    assert rows == [] and papers[0]['status'] == 'failed'
    assert 'structured reference sources are disabled' in papers[0]['failure_reason']
    assert pipeline.fetched == []


# ---------------------------------------------------------------------------
# Unstructured deposited references
# ---------------------------------------------------------------------------

class _Batcher:
    def __init__(self, parsed):
        self.parsed, self.texts = parsed, []

    def extract_references(self, checker, text):
        self.texts.append(text)
        return self.parsed


def _unstructured():
    return [
        {'title': 'Structured one', 'raw_text': 'Structured one', 'doi': '10.1/a', 'url': 'https://doi.org/10.1/a'},
        {'title': '', 'raw_text': 'White P. First string. J A. 2015.', 'doi': '10.1/b', 'url': 'https://doi.org/10.1/b', 'type': 'other'},
        {'title': '', 'raw_text': 'Black Q. Second string. J B. 2016.', 'doi': '', 'url': '', 'type': 'other'},
    ]


def test_unstructured_references_are_parsed_deterministically_without_an_llm():
    checker = SimpleNamespace(llm_extractor=None, extraction_method='crossref_deposited', _research_extraction_notes=[])
    references = _unstructured() + [{'title': '', 'raw_text': 'Personal communication.', 'doi': '', 'url': '', 'type': 'other'}]
    merged = _parse_unstructured_references(checker, references, _Batcher([]))
    assert [ref['title'] for ref in merged] == ['Structured one', 'First string', 'Second string', '']
    assert [ref.get('extraction_confidence') for ref in merged] == [None, 'low', 'low', None]
    # identifiers the source deposited are kept; fields come from the string
    assert merged[1]['doi'] == '10.1/b' and merged[1]['url'] == 'https://doi.org/10.1/b'
    assert merged[1]['year'] == 2015 and merged[1]['authors'] and merged[1]['type'] == 'non-arxiv'
    assert merged[1]['raw_text'] == 'White P. First string. J A. 2015.'
    assert references[1]['title'] == ''  # input list is not mutated
    assert checker.extraction_method == 'crossref_deposited'
    assert checker._research_extraction_notes == [
        '2 of 4 references were untagged citation strings parsed with deterministic heuristics (extraction_confidence=low)',
        '1 untagged citation strings could not be parsed and are reported as not_checked',
    ]


def test_author_year_strings_without_separators_get_the_right_title():
    from refchecker.core.bulk_pipeline import _parse_citation_string
    raw = ('James Bergstra Rémi Bardenet Yoshua Bengio and Balázs Kégl. 2011. '
           'Algorithms for Hyper-parameter Optimization. In NIPS. 2546--2554.')
    parsed = _parse_citation_string({'title': '', 'raw_text': raw, 'doi': '', 'url': ''})
    assert parsed['title'] == 'Algorithms for Hyper-parameter Optimization'
    assert parsed['authors'] == ['James Bergstra', 'Rémi Bardenet', 'Yoshua Bengio', 'Balázs Kégl']
    assert parsed['year'] == 2011 and parsed['venue'] == 'NIPS' and parsed['extraction_confidence'] == 'low'
    # a string the parser already splits correctly is left alone
    ok = _parse_citation_string({'title': '', 'doi': '', 'url': '', 'raw_text':
        'Kevin Jamieson and Ameet Talwalkar. 2016. Non-stochastic best arm identification. In AISTATS. 240--248.'})
    assert ok['title'] == 'Non-stochastic best arm identification' and ok['authors'] == ['Kevin Jamieson', 'Ameet Talwalkar']


def test_unparseable_strings_stay_unparsed():
    checker = SimpleNamespace(llm_extractor=None, extraction_method='pmc_jats', _research_extraction_notes=[])
    references = [{'title': '', 'raw_text': 'Personal communication.', 'doi': '', 'url': ''},
                  {'title': '', 'raw_text': 'ibid.', 'doi': '', 'url': ''}]
    assert _parse_unstructured_references(checker, references, _Batcher([])) is references


def test_deterministically_parsed_reference_is_verified_and_exported_as_low_confidence(pipeline):
    PAPERS['pmcid:PMC9'] = [
        _reference('A real paper about cells'),
        {'title': '', 'authors': [], 'year': None, 'venue': '', 'journal': '', 'url': '', 'doi': '', 'type': 'other',
         'raw_text': 'Hartwell J, Reyes M. A fabricated paper nobody wrote at all. J Scientometr. 2021;14:233-251.',
         'jats_publication_type': 'journal'},
    ]
    try:
        result = pipeline.run(['pmcid:PMC9'])
    finally:
        del PAPERS['pmcid:PMC9']
    tagged, parsed = sorted(result.rows, key=lambda row: row['ref_index'])
    assert tagged['extraction_confidence'] == 'normal' and parsed['extraction_confidence'] == 'low'
    assert parsed['ref_title'].startswith('A fabricated paper nobody wrote') and parsed['ref_year'] == 2021
    assert parsed['outcome'] == 'not_found' and parsed['flagged']  # it was sent to the sources
    paper = result.papers['pmcid:PMC9']
    assert paper['n_low_confidence'] == 1 and paper['extraction_method'] == 'pmc_jats'
    summary = json.load(open(result.export.summary_json))
    assert summary['overall']['references_low_extraction_confidence'] == 1
    assert summary['excluded_or_qualified_references']['flagged_with_low_extraction_confidence'] == 1


def test_unstructured_references_are_parsed_by_the_llm_and_keep_deposited_dois():
    checker = SimpleNamespace(llm_extractor=object(), extraction_method='crossref_deposited', _research_extraction_notes=[])
    batcher = _Batcher([{'title': 'First string', 'authors': ['P White'], 'year': 2015, 'doi': '10.9/wrong'},
                        {'title': 'Second string', 'authors': ['Q Black'], 'year': 2016}])
    merged = _parse_unstructured_references(checker, _unstructured(), batcher)
    assert batcher.texts == ['[1] White P. First string. J A. 2015.\n[2] Black Q. Second string. J B. 2016.']
    assert [ref['title'] for ref in merged] == ['Structured one', 'First string', 'Second string']
    assert merged[1]['doi'] == '10.1/b' and merged[1]['url'] == 'https://doi.org/10.1/b'
    assert merged[1]['raw_text'].startswith('White P.') and merged[2]['type'] == 'non-arxiv'
    assert checker.extraction_method == 'crossref_deposited+llm'


def test_misaligned_llm_parse_is_discarded():
    checker = SimpleNamespace(llm_extractor=object(), extraction_method='crossref_deposited', _research_extraction_notes=[])
    merged = _parse_unstructured_references(checker, _unstructured(), _Batcher([{'title': 'only one'}]))
    assert 'discarded to avoid misaligning identifiers' in checker._research_extraction_notes[0]
    # the deterministic parser takes over, so nothing from the misaligned LLM answer is used
    assert [ref['title'] for ref in merged] == ['Structured one', 'First string', 'Second string']
    assert merged[1]['extraction_confidence'] == 'low'
    assert checker.extraction_method == 'crossref_deposited'


# ---------------------------------------------------------------------------
# Source trace on the hybrid checker
# ---------------------------------------------------------------------------

def _bare_hybrid():
    return EnhancedHybridReferenceChecker.__new__(EnhancedHybridReferenceChecker)


def test_source_trace_lists_queried_and_failed_sources():
    checker = _bare_hybrid()
    attempted, failed = [], []
    checker._open_source_trace(attempted, failed)
    attempted.extend(['crossref', 'openalex'])
    failed.extend([
        {'name': 'semantic_scholar', 'failure_type': 'rate_limited', 'failure_detail': 'x' * 500, 'active': True},
        {'name': 'semantic_scholar', 'failure_type': 'timeout', 'failure_detail': '', 'active': True},
        {'name': 'dblp', 'failure_type': 'timeout', 'failure_detail': '', 'active': False},
    ])
    reference = {'title': 'x'}
    checker._stamp_source_trace(reference)
    trace = reference['_source_trace']
    assert trace['queried'] == ['crossref', 'openalex', 'semantic_scholar']
    assert [item['name'] for item in trace['failed']] == ['semantic_scholar']
    assert trace['failed'][0]['failure_type'] == 'rate_limited' and len(trace['failed'][0]['failure_detail']) == 200
    json.dumps(trace)
    # the trace is consumed: a second stamp without a new verification writes nothing
    other = {}
    checker._stamp_source_trace(other)
    assert other == {}


def test_source_trace_is_absent_when_no_verification_ran():
    reference = {}
    _bare_hybrid()._stamp_source_trace(reference)
    assert reference == {}


def test_source_trace_feeds_the_three_state_outcome():
    checker = _bare_hybrid()
    attempted, failed = ['crossref', 'openalex'], [{'name': 'openalex', 'failure_type': 'server_error', 'active': True}]
    checker._open_source_trace(attempted, failed)
    reference = {'title': 'x'}
    checker._stamp_source_trace(reference)
    unverified = [{'error_type': 'unverified'}]
    assert rx.classify_outcome(unverified, None, None, reference['_source_trace']) == 'indeterminate'
    assert rx.classify_outcome(unverified, None, None, {'queried': ['crossref'], 'failed': []}) == 'not_found'


def test_cache_hit_carries_the_source_trace_whichever_paper_finishes_first():
    from refchecker.core.bulk_pipeline import BulkVerificationCache

    cache = BulkVerificationCache()
    first = {'title': 'A real paper shared by both', 'authors': ['Ann Author'], 'year': 2020,
             '_source_trace': ANSWERED}
    cache.put(first, (None, 'https://example.org', {'title': 'x'}))
    second = {'title': 'A real paper shared by both', 'authors': ['Ann Author'], 'year': 2020}
    assert cache.get(second) is not None
    assert second['_source_trace'] == ANSWERED


def test_identifier_papers_keep_their_own_address_not_an_arxiv_link(pipeline):
    """DOI/PMID/PMCID inputs must be linked to their own page in exports."""
    result = pipeline.run(['pmcid:PMC3'])
    assert result.papers['pmcid:PMC3']['paper_url'] == 'https://pmc.example/PMC3'
    assert {row['paper_url'] for row in result.rows} == {'https://pmc.example/PMC3'}


@pytest.mark.parametrize('paper, source_url, expected', [
    (StructuredPaper('doi:10.1000/example.2020.001', canonical_url='https://doi.org/10.1000/example.2020.001'),
     '', 'https://doi.org/10.1000/example.2020.001'),
    (SimpleNamespace(file_path='x.pdf', is_url=False, get_short_id=lambda: '2401.00001'),
     'file:///x.pdf', 'https://arxiv.org/abs/2401.00001'),
    (SimpleNamespace(file_path='paper.pdf', is_url=False, get_short_id=lambda: 'local_paper'),
     'file:///paper.pdf', 'file:///paper.pdf'),
    (SimpleNamespace(file_path='https://example.org/p.pdf', is_url=True, get_short_id=lambda: 'url_p'),
     'https://example.org/p.pdf', 'https://example.org/p.pdf'),
    (SimpleNamespace(get_short_id=lambda: '2401.00002'), '', 'https://arxiv.org/abs/2401.00002'),
])
def test_paper_report_url(paper, source_url, expected):
    assert ArxivReferenceChecker._paper_report_url(None, paper, source_url) == expected


def test_failure_reasons_tell_throttling_and_reference_free_items_apart(pipeline):
    specs = ['doi:10.1000/throttled', 'doi:10.1000/erratum', 'doi:10.1000/missing']
    result = pipeline.run(specs)
    throttled = result.papers['doi:10.1000/throttled']
    assert throttled['status'] == 'failed' and throttled['failure_reason'].startswith('rate_limited:')
    erratum = result.papers['doi:10.1000/erratum']
    assert erratum['status'] == 'extraction_failed'
    assert erratum['failure_reason'].startswith('no_references_expected:')
    missing = result.papers['doi:10.1000/missing']
    assert missing['failure_reason'].startswith('no_structured_references:')
    # A structured identifier has no document to parse, so no LLM/GROBID hint.
    assert '--llm-provider' not in erratum['failure_reason'] + missing['failure_reason']


def test_a_refused_paper_is_asked_for_again_at_the_end(pipeline, monkeypatch, capsys):
    fetch, refusals = corpus.fetch_structured_paper, ['pmcid:PMC2']

    def refuse_once(spec_type, identifier, **kwargs):
        spec = corpus.canonical_spec(spec_type, identifier)
        if spec in refusals:
            refusals.remove(spec)
            pipeline.fetched.append(spec)
            raise SourceUnavailable('eutils.ncbi.nlm.nih.gov: HTTP 429 after 6 attempt(s)', rate_limited=True)
        return fetch(spec_type, identifier, **kwargs)

    monkeypatch.setattr(corpus, 'fetch_structured_paper', refuse_once)
    result = pipeline.run(['pmcid:PMC1', 'pmcid:PMC2', 'pmcid:PMC3'])
    assert pipeline.fetched.count('pmcid:PMC2') == 2
    assert {paper['status'] for paper in result.papers.values()} == {'ok'}
    assert sum(row['input_spec'] == 'pmcid:PMC2' for row in result.rows) == 2
    out = capsys.readouterr().out
    assert 'tried again at the end of the run' in out and 'could not be fetched (rate limit' not in out


def test_the_end_of_a_run_names_what_was_not_looked_at(pipeline, capsys):
    result = pipeline.run(['pmcid:PMC1', 'doi:10.1000/throttled', 'doi:10.1000/down', 'doi:10.1000/missing'])
    assert pipeline.fetched.count('doi:10.1000/throttled') == 2 and pipeline.fetched.count('doi:10.1000/missing') == 1
    out = capsys.readouterr().out
    assert ('The reference lists of 2 paper(s) could not be fetched (rate limit: 1, source unavailable: 1). '
            'They may well have one: doi:10.1000/throttled, doi:10.1000/down') in out
    assert '--retry-failed transient' in out
    assert '1 of 5 references (20.0%) were never looked up' in out
    assert result.export.load()
    summary = json.loads(open(f'{result.export.prefix}.summary.json', encoding='utf-8').read())['overall']
    assert (summary['papers_failed'], summary['papers_source_unavailable'], summary['not_checked']) == (2, 2, 1)


def test_a_stop_ends_the_wait_before_asking_again():
    import time
    started = time.monotonic()
    assert bulk_pipeline.wait_until(started + 30, lambda: True) is False
    assert bulk_pipeline.wait_until(started, lambda: True) is True
    assert time.monotonic() - started < 5


def test_retry_failed_transient_skips_papers_without_a_reference_list(pipeline):
    pipeline.run(SPECS)
    pipeline.fetched.clear()
    pipeline.down.clear()
    PAPERS['doi:10.1000/down'] = [_reference('A real paper about recovery')]
    try:
        result = pipeline.run(SPECS, retry_failed='transient')
    finally:
        del PAPERS['doi:10.1000/down']
    # Only the unreachable paper is asked again; the one with no reference
    # list (deterministic) keeps its row.
    assert pipeline.fetched == ['doi:10.1000/down']
    assert result.papers['doi:10.1000/down']['status'] == 'ok'
    missing = result.papers['doi:10.1000/missing']
    assert missing['status'] == 'extraction_failed' and missing['failure_reason'].startswith('no_structured_references:')
    assert len(rx.read_jsonl(result.export.papers_jsonl)) == 5


@pytest.mark.parametrize('value, expected', [
    (None, ''), (False, ''), ('', ''), ('false', ''),
    (True, 'all'), ('true', 'all'), ('1', 'all'), ('all', 'all'), ('ALL', 'all'), ('transient', 'transient'),
])
def test_normalize_retry_failed(value, expected):
    assert rx.normalize_retry_failed(value) == expected


def test_normalize_retry_failed_rejects_unknown_modes():
    with pytest.raises(ValueError, match='all, transient'):
        rx.normalize_retry_failed('sometimes')


@pytest.mark.parametrize('reason, transient', [
    ('rate_limited: api.crossref.org: HTTP 429 after 6 attempt(s)', True),
    ('source_unavailable: api.crossref.org: HTTP 503 after 6 attempt(s)', True),
    ('no_structured_references: nothing deposited', False),
    ('no_references_expected: erratum', False),
    ('', False), (None, False),
])
def test_is_transient_failure(reason, transient):
    assert rx.is_transient_failure(reason) is transient


@pytest.mark.parametrize('value, expected', [
    (None, []), (True, ['--retry-failed']), ('all', ['--retry-failed']),
    ('transient', ['--retry-failed', 'transient']),
])
def test_research_command_line_keeps_the_retry_failed_mode(value, expected):
    from refchecker.core.research_cli import research_command_line
    argv = research_command_line(SimpleNamespace(research_export='x', retry_failed=value))
    found = argv[argv.index('--retry-failed'):argv.index('--retry-failed') + len(expected)] if expected else []
    assert found == expected
    if not expected:
        assert '--retry-failed' not in argv


#: Columns that schemas 6 and 7 added to a schema 5 export.
_SCHEMA_6_COLUMNS = (
    'outcome_reason', 'outcome_reason_text', 'matched_by', 'title_as_parsed', 'title_repaired_from_doi', 'title_repair_doi',
    'title_repair_match', 'title_repair_similarity', 'merge_title', 'merge_doi', 'merge_source',
    'n_not_a_public_work', 'n_not_indexed_expected', *PLACE_COLUMNS,
)


def test_a_schema_5_export_is_resumed_retried_and_scored(pipeline, tmp_path):
    first = pipeline.run(['pmcid:PMC1', 'pmcid:PMC2'])

    def old(row):
        kept = {key: value for key, value in row.items() if key not in _SCHEMA_6_COLUMNS}
        return dict(kept, schema_version=5) if 'schema_version' in kept else kept
    for path in (first.export.references_jsonl, first.export.papers_jsonl):
        first.export._rewrite(path, [old(row) for row in rx.read_jsonl(path)])

    # Resume: the finished papers are kept, the new one is added beside them.
    pipeline.fetched.clear()
    resumed = pipeline.run(['pmcid:PMC1', 'pmcid:PMC2', 'pmcid:PMC3'])
    assert pipeline.fetched == ['pmcid:PMC3'] and len(resumed.rows) == 8
    assert sorted(row['schema_version'] for row in resumed.rows) == [5] * 7 + [rx.SCHEMA_VERSION]
    overall = json.load(open(resumed.export.summary_json))['overall']
    assert overall['references_all'] == 8 and overall['flagged_all'] == 1

    # Retry: a row asked again carries the new columns and the new version.
    result = pipeline.run(['pmcid:PMC1', 'pmcid:PMC2', 'pmcid:PMC3'], retry_indeterminate=True)
    by_title = {row['ref_title']: row for row in result.rows}
    retried = by_title['A paper the throttled source might know']
    assert retried['schema_version'] == rx.SCHEMA_VERSION and set(_SCHEMA_6_COLUMNS[:11]) <= set(retried)
    assert set(PLACE_COLUMNS) <= set(retried)
    assert by_title['A fabricated paper nobody wrote']['schema_version'] == 5
    assert len(result.rows) == 8

    # Score: sampling and scoring read rows of both versions.
    from refchecker.core.validation import score_validation, write_validation_sample
    sample = write_validation_sample(result.rows, str(tmp_path / 'old'), 4, seed=1)
    with open(sample['sheet'], newline='', encoding='utf-8') as handle:
        rows = list(csv.DictReader(handle))
    with open(sample['sheet'], 'w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(dict(row, rater_label='exists') for row in rows)
    score = score_validation(sample['key'], [sample['sheet']])
    assert score['flag_precision']['numerator'] == 0 and score['flag_precision']['denominator'] == 1
