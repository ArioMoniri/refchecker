"""Notices about cited works (refchecker.notices). Synthetic records only; no network."""

import csv
import io
import json
from contextlib import redirect_stdout

import pytest

from backend import retraction
from refchecker.notices import check_notices, summary_lines
from refchecker.notices import sources
from refchecker.notices.check import Lookups
from refchecker.notices.job import NoticeJob, group, job_from_args
from refchecker.utils.doi_batch import BatchResult

TITLE = 'Imaginary shunts in a fictional cohort'


def _update(kind, day, doi='10.5555/notice', source='retraction-watch'):
    return {'type': kind, 'DOI': doi, 'source': source, 'updated': {'date-parts': [day]}}


def _record(doi, title=TITLE, updates=(), **more):
    return {'DOI': doi, 'title': [title], 'type': 'journal-article', 'updated-by': list(updates), **more}


def _lookups(crossref=(), openalex=(), arxiv=None, failed=None):
    """Sources that hold the given records; *failed* maps a source to its reason."""
    failed = failed or {}

    def answer(name, held):
        def ask(ids):
            if name in failed:
                return BatchResult({}, [], {value: failed[name] for value in ids})
            return BatchResult({value: held[value] for value in ids if value in held}, [value for value in ids if value not in held], {})
        return ask
    return Lookups(
        answer('crossref', {record['DOI']: record for record in crossref}),
        answer('openalex', {doi: {'is_retracted': flag, 'display_name': TITLE} for doi, flag in dict(openalex).items()}),
        answer('arxiv', arxiv or {}))


def _one(ref, **held):
    result = check_notices([{'title': TITLE, **ref}], _lookups(**held))
    return result['results'][0]


def test_normalize_doi_variants():
    assert retraction.normalize_doi('https://doi.org/10.1000/abc') == '10.1000/abc'
    assert retraction.normalize_doi('doi:10.1000/abc') == '10.1000/abc'
    assert retraction.normalize_doi('10.1000/abc.') == '10.1000/abc'
    assert retraction.normalize_doi('not a doi') is None
    assert retraction.normalize_doi(None) is None


def test_the_old_import_path_is_the_shared_core():
    assert retraction.check_retractions is check_notices


@pytest.mark.parametrize('kind,status', [
    ('retraction', 'retracted'), ('Retraction', 'retracted'), ('partial_retraction', 'retracted'), ('withdrawal', 'withdrawn'),
    ('removal', 'withdrawn'), ('expression_of_concern', 'concern'), ('expression-of-concern', 'concern'),
    ('correction', 'corrected'), ('erratum', 'corrected'), ('corrigendum', 'corrected'),
    ('new_version', 'clean'), ('new_edition', 'clean'), ('some_unknown_type', 'clean'),
])
def test_update_types(kind, status):
    item = _one({'doi': '10.5555/a'}, crossref=[_record('10.5555/a', updates=[_update(kind, [2020, 2, 3])])])
    assert item['status'] == status
    if status != 'clean':
        assert item['notices'][0]['date'] == '2020-02-03' and item['notices'][0]['url'] == 'https://doi.org/10.5555/notice'


def test_the_most_serious_notice_wins_and_all_are_listed():
    item = _one({'doi': '10.5555/a'}, crossref=[_record('10.5555/a', updates=[
        _update('retraction', [2021, 5, 1], '10.5555/n2'), _update('correction', [2019, 1, 1], '10.5555/n1')])])
    assert item['status'] == 'retracted'
    assert [notice['kind'] for notice in item['notices']] == ['correction', 'retraction']


def test_one_notice_reported_twice_is_one_notice():
    item = _one({'doi': '10.5555/a'}, crossref=[_record('10.5555/a', updates=[
        _update('retraction', [2021, 5, 1]), _update('retraction', [2021, 4, 1], source='publisher')])])
    assert len(item['notices']) == 1
    assert item['notices'][0]['sources'] == ['Crossref (Retraction Watch)', 'Crossref (publisher)']
    assert item['notices'][0]['date'] == '2021-04-01'


@pytest.mark.parametrize('retracted,reinstated,status', [([2020, 1, 1], [2021, 1, 1], 'clean'), ([2022, 1, 1], [2021, 1, 1], 'retracted')])
def test_a_reinstatement_cancels_only_what_came_before(retracted, reinstated, status):
    item = _one({'doi': '10.5555/a'}, openalex={'10.5555/a': True}, crossref=[_record('10.5555/a', updates=[
        _update('retraction', retracted, '10.5555/n1'), _update('reinstatement', reinstated, '10.5555/n2')])])
    assert item['status'] == status and len(item['notices']) == 2


@pytest.mark.parametrize('title,status', [
    (f'RETRACTED: {TITLE}', 'retracted'), (f'Retracted Article: {TITLE}', 'retracted'), (f'WITHDRAWN: {TITLE}', 'withdrawn'),
    (f'REMOVED: {TITLE}', 'withdrawn'), ('Withdrawn patients in a fictional cohort', 'clean'),
    ('Retracted articles in fictional journals: a count', 'clean'), ('Removed: a memoir', 'clean'),
])
def test_the_title_of_the_record(title, status):
    item = _one({'title': title.split(': ', 1)[-1] if status != 'clean' else title, 'doi': '10.5555/a'}, crossref=[_record('10.5555/a', title)])
    assert item['status'] == status


def test_openalex_alone_can_flag_but_not_clear():
    assert _one({'doi': '10.5555/a'}, openalex={'10.5555/a': True})['notices'][0]['sources'] == ['OpenAlex']
    failed = _one({'doi': '10.5555/a'}, openalex={'10.5555/a': False}, failed={'crossref': 'rate_limited'})
    assert failed['status'] == 'unknown' and failed['lookup_failed'] == 'Crossref: rate_limited'
    assert _one({'doi': '10.5555/a'}, crossref=[_record('10.5555/a')], failed={'openalex': 'timeout'})['status'] == 'clean'


def test_no_record_and_no_identifier_are_not_clean():
    assert _one({'doi': '10.5555/a'})['status'] == 'unknown'
    assert _one({})['status'] == 'no_doi'


def test_a_notice_on_another_work_is_not_counted_against_the_reference():
    result = check_notices([{'title': 'Unrelated barriers of invented rivers', 'doi': '10.5555/a'}],
                           _lookups(crossref=[_record('10.5555/a', updates=[_update('retraction', [2020, 1, 1])])]))
    assert result['results'][0]['status'] == 'title_differs' and result['retracted'] == 0
    assert result['results'][0]['record_title'] == TITLE


def test_a_missing_subtitle_is_the_same_work():
    item = _one({'doi': '10.5555/a'}, crossref=[_record('10.5555/a', f'{TITLE}: a very long invented subtitle that goes on for many more words',
                                                        [_update('retraction', [2020, 1, 1])])])
    assert item['status'] == 'retracted'


def test_the_matched_doi_is_used_when_none_is_cited():
    for ref in ({'verified_doi': '10.5555/a'}, {'authoritative_urls': [{'type': 'doi', 'url': 'https://doi.org/10.5555/a'}]}):
        assert _one(ref, crossref=[_record('10.5555/a', updates=[_update('retraction', [2020, 1, 1])])])['status'] == 'retracted'


def test_a_reference_that_says_it_is_retracted():
    record = _record('10.5555/a', updates=[_update('retraction', [2020, 1, 1])])
    assert _one({'title': f'RETRACTED: {TITLE}', 'doi': '10.5555/a'}, crossref=[record])['acknowledged'] is True
    assert _one({'doi': '10.5555/a'}, crossref=[record])['acknowledged'] is False


# -- preprints ---------------------------------------------------------------

def _paper(**more):
    return {'title': TITLE, 'comment': '', 'summary': 'We study shunts.', 'doi': '', 'journal_ref': '', 'updated': '2022-03-04', **more}


@pytest.mark.parametrize('field,text,status', [
    ('comment', 'This paper has been withdrawn by the author', 'withdrawn'), ('comment', '12 pages. This paper has been withdrawn', 'withdrawn'),
    ('comment', 'Withdrawn: see abstract', 'withdrawn'), ('summary', 'This paper has been withdrawn due to an error.', 'withdrawn'),
    ('summary', 'We count articles. The first paper was withdrawn in 2001.', 'clean'), ('comment', 'Withdrawn from the 2001 workshop', 'clean'),
    ('comment', '12 pages', 'clean'),
])
def test_arxiv_withdrawals(field, text, status):
    assert _one({'arxiv_id': '2101.00001'}, arxiv={'2101.00001': _paper(**{field: text})})['status'] == status


def test_the_journal_version_of_an_arxiv_paper_and_its_retraction():
    journal = _record('10.5555/j', updates=[_update('retraction', [2023, 1, 1])], issued={'date-parts': [[2021]]}, **{'container-title': ['J Example Stud']})
    item = _one({'arxiv_id': '2101.00001v2', 'venue': 'arXiv preprint'}, arxiv={'2101.00001': _paper(doi='10.5555/j')}, crossref=[journal])
    assert item['status'] == 'clean'      # the notice is on the journal version, and is shown there
    assert (item['published']['venue'], item['published']['year'], item['published']['status']) == ('J Example Stud', 2021, 'retracted')
    assert 'that version: Retraction' in '\n'.join(summary_lines({**check_notices([], _lookups()), 'results': [item], 'published_versions': 1}))


def test_a_preprint_doi_and_its_journal_version():
    preprint = _record('10.5555/p', type='posted-content', relation={'is-preprint-of': [{'id-type': 'doi', 'id': '10.5555/j'}]})
    held = {'crossref': [preprint, _record('10.5555/j', 'Imaginary shunts, revised')]}
    assert _one({'doi': '10.5555/p', 'venue': 'bioRxiv'}, **held)['published']['title'] == 'Imaginary shunts, revised'
    # The citation already names the journal.
    assert _one({'doi': '10.5555/p', 'venue': 'J Example Stud'}, **held)['published'] is None


def test_a_citation_of_the_journal_version_is_checked_there():
    ref = {'doi': '10.5555/j', 'arxiv_id': '2101.00001', 'venue': 'J Example Stud'}
    item = _one(ref, crossref=[_record('10.5555/j')], arxiv={'2101.00001': _paper(comment='This paper has been withdrawn')})
    assert item['doi'] == '10.5555/j' and item['status'] == 'clean' and item['published'] is None


def test_a_cited_preprint_matched_to_its_journal_record():
    ref = {'doi': '10.5555/j', 'arxiv_id': '2101.00001', 'venue': 'arXiv', 'authoritative_urls': [{'type': 'doi', 'url': 'https://doi.org/10.5555/j'}]}
    item = _one(ref, crossref=[_record('10.5555/j')], arxiv={'2101.00001': _paper()})
    assert item['arxiv_id'] == '2101.00001' and item['published']['doi'] == '10.5555/j'


@pytest.mark.parametrize('value,found', [
    ('2101.00001v3', '2101.00001'), ('https://arxiv.org/abs/hep-th/9901001', 'hep-th/9901001'), ('10.48550/arXiv.2101.00001', '2101.00001'),
    ('arXiv:2101.00001', '2101.00001'), ('10.5555/2101.00001', ''), ('https://example.org/2101.00001', ''), (None, ''),
    ('https://arxiv.org/pdf/2101.00001v1.pdf', '2101.00001'),
])
def test_arxiv_ids(value, found):
    assert sources.arxiv_id(value) == found


# -- the lookups -------------------------------------------------------------

class _Response:
    def __init__(self, status=200, payload=None, content=b''):
        self.status_code, self._payload, self.content = status, payload, content

    def json(self):
        if self._payload is None:
            raise ValueError
        return self._payload


FEED = b'''<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/2101.00001v2</id><title>Imaginary
 shunts</title><summary> This paper has been withdrawn </summary><updated>2022-03-04T00:00:00Z</updated>
<arxiv:comment>x</arxiv:comment><arxiv:doi>10.5555/j</arxiv:doi></entry></feed>'''


@pytest.fixture
def arxiv_http(monkeypatch):
    from refchecker.core import corpus
    from refchecker.utils.arxiv_rate_limiter import ArXivRateLimiter
    monkeypatch.setattr(ArXivRateLimiter.get_instance(), 'wait', lambda: 0.0)

    def use(answer):
        monkeypatch.setattr(corpus, '_http_get', lambda url, params, **_: answer(url, params))
    return use


def test_arxiv_feed(arxiv_http):
    arxiv_http(lambda url, params: _Response(content=FEED))
    result = sources.arxiv_records(['2101.00001', '2101.00002'])
    assert result.found['2101.00001']['title'] == 'Imaginary shunts' and result.found['2101.00001']['doi'] == '10.5555/j'
    assert result.missing == ['2101.00002'] and not result.failed


def test_one_malformed_arxiv_id_does_not_cost_the_others(arxiv_http):
    arxiv_http(lambda url, params: _Response(400) if '9999.99999' in params['id_list'] else _Response(content=FEED))
    result = sources.arxiv_records(['2101.00001', '9999.99999', '2101.00002'])
    assert set(result.found) == {'2101.00001'} and result.failed == {'9999.99999': 'bad_request'} and result.missing == ['2101.00002']


@pytest.mark.parametrize('content', [b'<html><body>busy</body></html>', b'not xml <'])
def test_an_unreadable_arxiv_answer_is_a_failure(arxiv_http, content):
    arxiv_http(lambda url, params: _Response(content=content))
    assert sources.arxiv_records(['2101.00001']).failed == {'2101.00001': 'unreadable_answer'}


def test_crossref_answers(arxiv_http):
    def answer(url, params):
        if 'filter' in params:
            assert params['filter'] == 'doi:10.5555/a,doi:10.5555/b'
            return _Response(payload={'message': {'items': [_record('10.5555/A')]}})
        assert url.endswith('/works/10.5555/c%2Cd')
        return _Response(404)
    arxiv_http(answer)
    result = sources.crossref_records(['10.5555/a', '10.5555/b', '10.5555/c,d'])
    assert set(result.found) == {'10.5555/a'} and sorted(result.missing) == ['10.5555/b', '10.5555/c,d']


# -- command line and bulk ---------------------------------------------------

class _Args:
    check_retractions, retractions_output, benchmark = True, None, None


def test_options():
    args = _Args()
    assert isinstance(job_from_args(args), NoticeJob)
    args.benchmark = 'x.csv'
    with pytest.raises(ValueError):
        job_from_args(args)
    args.check_retractions, args.retractions_output = False, 'out'
    with pytest.raises(ValueError):
        job_from_args(args)
    assert group(None, None) is None


def test_single_bulk_and_web_give_the_same_result(tmp_path):
    held = _lookups(crossref=[_record('10.5555/a', updates=[_update('retraction', [2020, 1, 1])])])
    ref = {'title': TITLE, 'authors': ['A Roe'], 'venue': 'J Example Stud'}
    outcome = ([], 'https://doi.org/10.5555/a', {'title': TITLE, 'externalIds': {'DOI': '10.5555/a'}})
    web = check_notices([{'index': 1, 'title': TITLE, 'venue': 'J Example Stud', 'doi': '10.5555/a',
                          'authoritative_urls': [{'type': 'doi', 'url': 'https://doi.org/10.5555/a'}]}], held)

    class Paper:
        title = '=Synthetic paper'
        get_short_id = staticmethod(lambda: 'p1')

    lines = []
    NoticeJob(str(tmp_path / 'one'), lines.append, held).check_paper(None, Paper, [(ref, outcome)], [])
    bulk = NoticeJob(str(tmp_path / 'many'), lines.append, held)
    several = group(bulk, NoticeJob(None, lambda _: None, held))
    several.start_files(resume=False)
    several.stage(0, None, Paper, [(ref, outcome)], {'id': 'p1', 'title': Paper.title, 'input': 'a.bib'})
    several.complete(0, [])
    several.finish_files()
    several.close()
    for name in ('one', 'many'):
        record = json.loads((tmp_path / f'{name}.notices.jsonl').read_text())
        assert record['results'] == web['results'] and record['counts'] == web['counts']
        rows = list(csv.DictReader((tmp_path / f'{name}.notices.csv').open(encoding='utf-8-sig')))
        assert rows[0]['status'] == 'retracted' and rows[0]['ref_index'] == '1' and rows[0]['paper_title'] == "'=Synthetic paper"
        assert rows[0]['lookup_failed'] == ''
    assert any('1 retracted' in line for line in lines)


def test_a_failure_in_the_lookup_does_not_stop_the_run():
    def broken(_ids):
        raise RuntimeError
    lines = []
    job = NoticeJob(None, lines.append, Lookups(crossref=broken))
    job.stage(0, None, None, [({'title': TITLE, 'doi': '10.5555/a'}, None)], {'id': 'p1'})
    job.complete(0, [])
    assert 'unexpected error (RuntimeError)' in lines[0]


def test_other_input_types():
    assert check_notices(None, _lookups())['checked'] == 0
    assert check_notices(['garbage', {'title': TITLE}], _lookups())['checked'] == 1
    out = io.StringIO()
    with redirect_stdout(out):
        print('\n'.join(summary_lines(check_notices([{'title': TITLE, 'doi': '10.5555/a'}], _lookups(failed={'crossref': 'timeout'})))))
    assert '1 could not be checked (1 lookups got no answer' in out.getvalue()


# -- statements that would be wrong about the cited work ---------------------

RETRACTED = _update('retraction', [2020, 1, 1])


def test_the_cited_doi_is_checked_too_when_the_match_has_another():
    """The matched record is clean, the DOI the author printed is retracted."""
    ref = {'doi': '10.5555/cited', 'verified_doi': '10.5555/matched'}
    item = _one(ref, crossref=[_record('10.5555/matched'), _record('10.5555/cited', updates=[RETRACTED])])
    assert item['status'] == 'retracted' and item['doi'] == '10.5555/cited'
    item = _one(ref, crossref=[_record('10.5555/matched'), _record('10.5555/cited', 'Invented rivers of the north', [RETRACTED])])
    assert item['status'] == 'title_differs' and item['doi'] == '10.5555/cited'
    item = _one(ref, crossref=[_record('10.5555/matched', updates=[RETRACTED]), _record('10.5555/cited')])
    assert item['status'] == 'retracted' and item['doi'] == '10.5555/matched'


def test_a_record_of_another_work_does_not_clear_the_cited_one():
    result = check_notices([{'title': 'Unrelated barriers of invented rivers', 'doi': '10.5555/a'}], _lookups(crossref=[_record('10.5555/a')]))
    assert result['results'][0]['status'] == 'unknown' and result['counts']['clean'] == 0
    assert 'the others have no record under this title' in '\n'.join(summary_lines(result))


@pytest.mark.parametrize('cited', [f'Comment on: {TITLE}', f'Reply to "{TITLE}"', f'Letter to the editor: {TITLE}'])
def test_a_comment_on_a_retracted_work_is_not_that_work(cited):
    assert _one({'title': cited, 'doi': '10.5555/a'}, crossref=[_record('10.5555/a', updates=[RETRACTED])])['status'] == 'title_differs'


def test_retraction_as_a_medical_word_does_not_acknowledge_a_notice():
    title = 'Brain retraction injury and opioid withdrawal in a fictional cohort'
    record = _record('10.5555/a', title, [RETRACTED])
    ref = {'title': title, 'doi': '10.5555/a', 'raw_text': f'Roe A. {title}. J Example Stud 2020;1:1-2.'}
    assert _one(ref, crossref=[record])['acknowledged'] is False
    assert _one({**ref, 'raw_text': ref['raw_text'] + ' [Retracted]'}, crossref=[record])['acknowledged'] is True


def test_a_partial_retraction_is_not_called_a_full_one():
    result = check_notices([{'title': TITLE, 'doi': '10.5555/a'}],
                           _lookups(crossref=[_record('10.5555/a', updates=[_update('partial_retraction', [2020, 1, 1])])]))
    lines = summary_lines(result)
    assert '  Retracted, in full or in part' in lines and any('Partial retraction 2020' in line for line in lines)


@pytest.mark.parametrize('comment,status', [
    ('The paper was withdrawn from an imaginary conference and is revised here', 'clean'),
    ('This submission was withdrawn from ExampleConf 2020', 'clean'),
    ('This paper has been withdrawn from arXiv', 'withdrawn'), ('This paper has been withdrawn by the authors', 'withdrawn'),
])
def test_a_withdrawn_conference_submission_is_not_a_withdrawn_paper(comment, status):
    assert _one({'arxiv_id': '2101.00001'}, arxiv={'2101.00001': _paper(comment=comment)})['status'] == status


def test_a_typing_error_and_a_missing_subtitle_are_still_the_same_work():
    record = _record('10.5555/a', f'{TITLE}: a very long invented subtitle that goes on for many more words', [RETRACTED])
    assert _one({'title': TITLE.replace('Imaginary', 'Imagnary'), 'doi': '10.5555/a'}, crossref=[record])['status'] == 'retracted'
    assert _one({'title': 'Imaginary shunts in a real cohort of children', 'doi': '10.5555/a'}, crossref=[record])['status'] == 'title_differs'
