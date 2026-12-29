"""A record by the cited authors under another title is not the cited work."""

import asyncio
import json
from pathlib import Path

import pytest

from tests.http_replay import SYNTHETIC_SOURCES, one_source_holds
from refchecker.core import bulk_pipeline
from refchecker.core.benchmark import BenchmarkItem, build_reference
from refchecker.core.hallucination_policy import build_hallucination_error_entry, run_hallucination_check
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.utils.same_work import identifier_agrees, is_another_work, title_agreement

CASES = json.loads((Path(__file__).parents[1] / 'fixtures/detection_regression/same_authors.json').read_text(encoding='utf-8'))['cases']
BY_ID = {case['id']: case for case in CASES}
COMMON = {'author': 'B. Alder and C. Birch and D. Cedar', 'year': 2018, 'journal': 'Journal of Example Radiology'}


def _checker(**options):
    return ArxivReferenceChecker(llm_config={'disabled': True}, **options)


def _check(case, source='semantic_scholar'):
    checker = _checker()
    reference = build_reference(checker, BenchmarkItem('x', False, {**COMMON, **case['cited']}, entry_type='article'))
    with one_source_holds(source, {**COMMON, **case['record']}):
        errors, url, data = checker.verify_reference(None, reference)
    return reference, errors or [], url, data


@pytest.mark.parametrize('case', CASES, ids=lambda case: case['id'])
def test_whether_semantic_scholars_record_is_the_cited_work(case, monkeypatch):
    reference, errors, _url, data = _check(case)
    if case['matched']:
        assert data and data['title'] == case['record']['title']
        return
    _assert_unmatched(reference, errors, data, 'semantic_scholar')
    # Without the rule the source's record would have been taken.
    monkeypatch.setattr('refchecker.utils.same_work.is_another_work', lambda *_args: False)
    assert _check(case)[3]['title'] == case['record']['title']


@pytest.mark.parametrize('source', sorted(SYNTHETIC_SOURCES))
def test_no_source_gets_another_work_accepted(source, monkeypatch):
    case = BY_ID['close-sister-article-other-place']
    reference, errors, _url, data = _check(case, source)
    _assert_unmatched(reference, errors, data, source)
    if source == 'pubmed':  # Crossref and OpenAlex refuse such a title themselves
        monkeypatch.setattr('refchecker.utils.same_work.is_another_work', lambda *_args: False)
        assert _check(case, source)[3]


def test_a_local_database_is_held_to_the_same_rule():
    class Database:
        def verify_reference(self, _reference):
            return {'title': BY_ID['other-place']['record']['title'], 'authors': [{'name': 'B. Alder'}], 'year': 2018}, [], None

    hybrid = _checker().non_arxiv_checker
    reference = {**BY_ID['other-place']['cited'], 'authors': ['B. Alder'], 'year': 2018}
    assert hybrid._try_api('local_s2', Database(), reference)[3:5] == (False, 'not_found')
    assert hybrid._try_api('local_s2', Database(), dict(reference, title='Outcomes of fictional graft placement'))[3]


def _assert_unmatched(reference, errors, data, source):
    assert data is None
    unverified = [error for error in errors if error.get('error_type') == 'unverified']
    assert len(unverified) == 1 and unverified[0]['sources_negative'] == unverified[0]['sources_checked']
    assert reference['_source_trace']['answers'][source]['state'] == 'negative'


def test_the_record_found_is_named_as_a_hint():
    case = BY_ID['other-place']
    _reference, errors, _url, _data = _check(case)
    notes = [error['info_details'] for error in errors if error.get('info_type') == 'author_near_miss']
    assert len(notes) == 1
    assert case['record']['title'] in notes[0] and 'Semantic Scholar has another work by the cited authors' in notes[0]
    assert 'may give a wrong title' in notes[0] and 'fabricat' not in str(errors).lower()


def test_the_export_calls_it_not_found_with_the_near_miss():
    from refchecker.core.research_export import build_reference_row
    case = BY_ID['other-place']
    reference, errors, url, data = _check(case)
    row = build_reference_row({'paper_id': 'p'}, 1, reference, errors, url, data, source_trace=reference['_source_trace'])
    assert (row['outcome'], row['near_miss_source'], row['near_miss_title']) == ('not_found', 'semantic_scholar', case['record']['title'])
    assert 'first_author' in row['near_miss_agree'] and 'title' in row['near_miss_conflict']


class _Model:
    available = True

    def __init__(self):
        self.asked = 0

    def assess(self, _entry, *_args, **_kwargs):
        self.asked += 1
        return {'verdict': 'UNCERTAIN', 'explanation': 'No source was found.', 'web_search': None}


def test_the_hallucination_rules_decide_and_none_calls_it_fabricated_alone():
    reference, errors, url, _data = _check(BY_ID['other-place'])
    entry = build_hallucination_error_entry(errors, reference, verified_url=url or '')
    assert run_hallucination_check(entry) is None  # without a model: unverified, no verdict
    model = _Model()
    verdict = run_hallucination_check(entry, llm_client=model)
    assert model.asked == 1 and verdict['verdict'] == 'UNCERTAIN'


def test_a_real_work_cited_with_a_wrong_title_stays_a_title_error():
    for name in ('miscited-title-same-place', 'miscited-title-same-doi'):
        reference, errors, url, _data = _check(BY_ID[name])
        assert [error['error_type'] for error in errors if error.get('error_type')] == ['title']
        assert run_hallucination_check(build_hallucination_error_entry(errors, reference, verified_url=url)) is None


BIB = """@article{a, author={B. Alder and C. Birch and D. Cedar}, title={%s}, journal={Journal of Example Radiology},
 year={2018}, volume={69}, pages={1197--1202}}
"""


def test_single_bulk_and_web_agree(tmp_path, monkeypatch, capsys):
    from backend import database, refchecker_wrapper
    case = BY_ID['other-place']
    path = tmp_path / 'refs.bib'
    path.write_text(BIB % case['cited']['title'], encoding='utf-8')
    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    db = database.Database(str(tmp_path / 'web.db'))
    asyncio.run(db.init_db())
    monkeypatch.setattr(database, 'db', db)
    with one_source_holds('semantic_scholar', {**COMMON, **case['record']}):
        single = _checker(report_file=str(tmp_path / 'one.json'))
        single.run(local_pdf_path=str(path))
        printed = capsys.readouterr().out
        bulk = _checker(report_file=str(tmp_path / 'many.json'))
        bulk_pipeline.run_bulk_paper_check(bulk, [str(path)])
        web = asyncio.run(refchecker_wrapper.ProgressRefChecker(use_llm=False, enrich_enabled=False).check_paper(str(path), 'file'))
    assert single.total_unverified_refs == bulk.total_unverified_refs == web['summary']['unverified_count'] == 1
    assert single.total_errors_found == bulk.total_errors_found == web['summary']['errors_count'] == 0
    assert 'another work by the cited authors' in printed
    assert 'another work by the cited authors' in str(web['references'][0]['reference_notes'])
    for name in ('one', 'many'):
        assert 'another work by the cited authors' in (tmp_path / f'{name}.json').read_text(encoding='utf-8')


@pytest.mark.parametrize('reference, record, expected', [
    ({'doi': 'https://doi.org/10.5555/A.1'}, {'doi': '10.5555/a.1'}, True),
    ({'doi': '10.5555/a.10'}, {'doi': '10.5555/a.1'}, False),
    ({'pmid': '12345678'}, {'externalIds': {'PubMed': '12345678'}}, True),
    ({'url': 'https://pubmed.ncbi.nlm.nih.gov/12345678/'}, {'pmid': '12345678'}, True),
    ({'url': 'https://pubmed.ncbi.nlm.nih.gov/123456789/'}, {'pmid': '12345678'}, False),
    ({'url': 'https://pmc.ncbi.nlm.nih.gov/articles/PMC123/'}, {'externalIds': {'PubMedCentral': '123'}}, True),
    ({'doi': '10.48550/arXiv.2401.00001'}, {'externalIds': {'ArXiv': '2401.00001'}}, True),
    ({'journal': 'arXiv preprint arXiv:2401.00001'}, {'externalIds': {'ArXiv': '2401.00001v2'}}, True),
    ({'url': ''}, {'externalIds': None}, False),
])
def test_identifiers_tie_a_citation_to_a_record(reference, record, expected):
    assert identifier_agrees(reference, record) is expected


def test_short_or_missing_titles_are_no_reason_to_refuse_a_record():
    assert not is_another_work({'title': ''}, {'title': 'Outcomes of a fictional graft'})
    assert not is_another_work({'title': 'Outcomes of a fictional graft'}, {'title': None})
    assert title_agreement('Osteoporosis', 'Osteoporosis') == 1.0
