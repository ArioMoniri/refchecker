"""A work listed twice: both entries are checked, and the second names the first. Synthetic references only."""

import asyncio
import json

import pytest

from refchecker.core import bulk_pipeline
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.utils.repeated_references import KEY, mark_repeated_references, refresh_result_notes, same_work

TITLE = 'Imaginary shunts in a fictional cohort'
BIB = '''@article{a, title={%s}, author={Roe, Ann and Doe, Ben}, journal={J Example Stud}, year={2020}, doi={10.5555/a}}
@article{b, title={Invented rivers and their fictional barriers}, author={Alder, Cy}, journal={J Example Stud}, year={2019}, doi={10.5555/b}}
@article{c, title={%s}, author={Roe, Ann and Doe, Ben}, journal={J Example Stud}, year={2021}}
''' % (TITLE, TITLE.title())


@pytest.mark.parametrize('second,same', [
    ({}, True), ({'title': TITLE.upper() + '.'}, True), ({'year': 2021}, True), ({'year': 2024}, False), ({'doi': '10.5555/b'}, False),
    ({'doi': 'https://doi.org/10.5555/A'}, True), ({'authors': ['Alder, B.']}, False), ({'authors': ['Alder, B.'], 'year': 2021}, False),
    ({'title': 'Editorial'}, False), ({'title': ''}, False),
])
def test_same_work(second, same):
    first = {'title': TITLE, 'authors': ['Ann Roe'], 'year': 2020, 'doi': '10.5555/a' if 'doi' in second else ''}
    assert same_work(first, {**first, **second}) is same


def test_short_titles_need_the_same_author():
    first = {'title': 'Editorial', 'authors': ['Ann Roe'], 'year': 2020}
    assert not same_work(first, {**first, 'authors': ['Ben Doe']}) and same_work(first, dict(first))


@pytest.mark.parametrize('one,other,same', [
    ({'authors': ['Li X']}, {'authors': ['Wu Y']}, False), ({'authors': ['Li X']}, {'authors': ['X. Li']}, True),
    ({'authors': ['Roe JA']}, {'authors': ['Doe JA']}, False), ({'authors': ['Anna Roe']}, {'authors': ['Anna Doe']}, False),
    ({'authors': ['\u5c71\u7530 \u592a\u90ce']}, {'authors': ['\u9234\u6728 \u82b1\u5b50']}, False), ({'authors': ['Ann Roe']}, {'authors': []}, True),
    ({'authors': ['Roe A'], 'venue': 'J Example Stud'}, {'authors': ['Roe A'], 'venue': 'Example Lancet'}, False),
    ({'authors': ['Roe A'], 'volume': '1'}, {'authors': ['Roe A'], 'volume': '2'}, False),
])
def test_a_shared_title_is_not_enough(one, other, same):
    """'Editorial' by two people, in two journals or in two volumes is two works."""
    base = {'title': 'Editorial', 'year': 2020}
    assert same_work({**base, **one}, {**base, **other}) is same


def test_volumes_of_one_title_are_not_repeats():
    book = {'title': 'A long handbook of invented devices', 'authors': ['Ann Roe'], 'year': 2020}
    assert not same_work({**book, 'volume': '1'}, {**book, 'volume': '2'})


def test_every_repeat_names_the_first_entry():
    refs = [{'title': TITLE}, {'title': 'Other work'}, {'title': TITLE}, {'title': TITLE, KEY: 9}, {'title': 'New', KEY: 1}]
    assert mark_repeated_references(refs) == 2
    assert [ref.get(KEY) for ref in refs] == [None, None, 1, 1, None]


@pytest.fixture
def verified(monkeypatch, tmp_path):
    asked = []

    def verify(_self, _paper, reference):
        asked.append(reference['title'])
        issue = {'warning_type': 'year', 'warning_details': 'Year mismatch', 'ref_year_correct': 2020}
        return ([issue] if str(reference['year']) == '2021' else None), 'https://doi.org/10.5555/a', {'title': TITLE, '_matched_database': 'CrossRef'}

    monkeypatch.setenv('REFCHECKER_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(ArxivReferenceChecker, 'verify_reference', verify)
    monkeypatch.setattr(bulk_pipeline, '_batch_prefetch_ss_metadata', lambda *_a, **_k: None)
    (tmp_path / 'refs.bib').write_text(BIB, encoding='utf-8')
    return tmp_path / 'refs.bib', asked


def _checker(**options):
    return ArxivReferenceChecker(llm_config={'disabled': True}, **options)


@pytest.fixture
def web_results(verified, monkeypatch, tmp_path):
    """What the web app stores and counts for the same file."""
    from backend import database, refchecker_wrapper
    db = database.Database(str(tmp_path / 'web.db'))
    asyncio.run(db.init_db())
    monkeypatch.setattr(database, 'db', db)
    checker = refchecker_wrapper.ProgressRefChecker(use_llm=False, enrich_enabled=False)
    shared = _checker()

    def verify(reference):
        errors, url, data = shared.verify_reference(None, reference)
        return data, errors, url

    monkeypatch.setattr(checker, '_verify_reference', verify)
    monkeypatch.setattr(checker.checker, 'prefetch_dois', lambda _refs: 0)
    outcome = asyncio.run(checker.check_paper(str(verified[0]), 'file'))
    return outcome, db


@pytest.mark.parametrize('parallel', [False, True])
def test_single_bulk_and_web_report_the_same_entries(verified, web_results, tmp_path, capsys, parallel):
    path, _asked = verified
    single = _checker(enable_parallel=parallel, report_file=str(tmp_path / 'one.json'))
    single.run(local_pdf_path=str(path))
    single_text = capsys.readouterr().out
    bulk = _checker(enable_parallel=parallel, report_file=str(tmp_path / 'many.json'))
    bulk_pipeline.run_bulk_paper_check(bulk, [str(path)])
    bulk_text = capsys.readouterr().out

    outcome, _db = web_results
    summary = outcome['summary']
    counts = [(checker.total_references_processed, checker.total_errors_found, checker.total_warnings_found, checker.total_info_found)
              for checker in (single, bulk)]
    assert counts == [(3, 0, 1, 0)] * 2
    assert (summary['total_refs'], summary['errors_count'], summary['warnings_count'], summary['suggestions_count']) == (3, 0, 1, 0)

    note = 'Same work as reference 1, listed again.'
    assert note in single_text and '1 of 3 entries repeat a work listed earlier' in single_text
    assert 'Reference 3 lists the same work as reference 1' in bulk_text
    assert [[item['text'] for item in ref.get('reference_notes') or []] for ref in outcome['references']] == [[], [], [note]]
    for name in ('one', 'many'):
        records = json.loads((tmp_path / f'{name}.json').read_text())['records']
        assert [record['ref_title'] for record in records] == [TITLE.title()]


def test_two_entries_of_one_list_are_not_an_earlier_check(web_results):
    """Whatever finishes first: only a later check compares itself with this one."""
    outcome, _db = web_results
    assert 'cited_differently' not in str(outcome['references'])
    assert outcome['summary']['warnings_count'] == 1


def test_an_identical_repeat_is_looked_up_once_in_bulk(verified, tmp_path):
    path, asked = verified
    path.write_text(BIB.replace('year={2021}', 'year={2020}, doi={10.5555/a}').replace(TITLE.title(), TITLE), encoding='utf-8')
    bulk = _checker(enable_parallel=False)
    bulk_pipeline.run_bulk_paper_check(bulk, [str(path)])
    assert bulk.total_references_processed == 3 and asked.count(TITLE) == 1


def test_the_web_note_follows_the_list(web_results):
    outcome, db = web_results
    refs = outcome['references']
    refs.pop(1)
    refresh_result_notes(refs)
    assert refs[1][KEY] == 1
    refs.reverse()
    refresh_result_notes(refs)
    assert KEY not in refs[0] and refs[1]['reference_notes'][0]['text'].startswith('Same work as reference 1')
    refresh_result_notes(refs[1:])
    assert refs[1]['reference_notes'] == []

    async def stored():
        return await db.lookup_verified_reference({'title': TITLE.title(), 'authors': ['Ann Roe', 'Ben Doe'], 'year': 2021, 'venue': 'J Example Stud'})
    row = asyncio.run(stored())
    assert row is None or not row['result'].get('reference_notes')      # the next paper does not inherit it


def test_the_numbering_audit_names_the_repeat():
    from refchecker.claims.numbering import inline_citation_report
    refs = [{'index': n, 'title': title, 'authors': ['Ann Roe'], 'year': 2020} for n, title in enumerate(
        [TITLE, 'Invented rivers and barriers', 'Fictional bridges of the north', TITLE], 1)]
    text = 'We follow earlier work on shunts [1]. Rivers were described before [2], and so were bridges [3]. The cohort was small [4]. ' * 6
    report = inline_citation_report(text, refs)
    found = [issue for issue in report['issues'] if issue['type'] == 'duplicate']
    assert [issue['ref_index'] for issue in found] == [4] and 'same work as reference 1' in found[0]['detail']
    assert report['counts']['duplicates'] == 1


def test_a_preprint_is_compared_with_its_own_record_in_bulk_too(monkeypatch, tmp_path, capsys):
    """Semantic Scholar holds some preprints under the title of the journal version; the cited DOI's record decides."""
    from refchecker.checkers.semantic_scholar import NonArxivReferenceChecker
    from refchecker.checkers.crossref import CrossRefReferenceChecker
    record = {'DOI': '10.5555/preprint', 'title': [TITLE], 'type': 'posted-content', 'author': [{'given': 'Ann', 'family': 'Roe'}],
              'issued': {'date-parts': [[2020]]}, 'institution': [{'name': 'bioRxiv'}], 'URL': 'https://doi.org/10.5555/preprint'}
    merged = {'paperId': 'x1', 'title': 'Another name for the final article', 'authors': [{'name': 'Ann Roe'}], 'year': 2021,
              'venue': 'J Example Stud', 'externalIds': {'DOI': '10.5555/preprint'}}
    monkeypatch.setattr(CrossRefReferenceChecker, 'get_work_by_doi', lambda _self, _doi: record)
    monkeypatch.setattr(NonArxivReferenceChecker, '_s2_get', lambda *_a, **_k: type('R', (), {'status_code': 200, 'json': lambda _s: merged})())
    path = tmp_path / 'one.bib'
    path.write_text('@article{a, title={%s}, author={Roe, Ann}, journal={bioRxiv}, year={2020}, doi={10.5555/preprint}}' % TITLE, encoding='utf-8')
    totals = []
    for bulk in (False, True):
        checker = _checker(enable_parallel=False)
        if bulk:
            bulk_pipeline.run_bulk_paper_check(checker, [str(path)])
        else:
            checker.run(local_pdf_path=str(path))
        totals.append((checker.total_references_processed, checker.total_errors_found, checker.total_warnings_found, checker.total_unverified_refs))
    assert totals[0] == totals[1] and totals[1][1] == 0
