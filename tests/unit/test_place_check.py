"""What stands at the cited page and DOI, and near misses by the first author. All citations are invented.

PubMed and Crossref are replaced at the request level, so the queries, the
comparison rules and the sentences are all exercised. No network.
"""

import csv
import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.export import serialize_check_to_markdown
from refchecker.checkers.pubmed import PubMedReferenceChecker
from refchecker.core import bulk_pipeline, hallucination_policy, place_check as pc, research_export as rx
from refchecker.core.locator_check import LocatorChecker
from refchecker.llm.hallucination_verifier import build_assessment_prompt
from refchecker.utils.error_utils import is_note, result_remarks
from refchecker.utils.plaintext_reference_parser import parse_citation_string

from tests.conftest import PLACE_CHECK
from tests.unit.test_doi_title_repair import _hybrid, _offline  # noqa: F401
from tests.unit.test_not_found_kinds import PLACE_LOOKUP, _NoMatch
from tests.unit.test_reference_kinds_path_parity import PAPER, _cli, _web

ABBREVIATION, JOURNAL = 'J Example Med', 'Journal of Example Medicine'


def _article(pages, title='Gadget calibration in imaginary wards', authors=('Poe A', 'Moe B'), issue='3', volume='12', year=2020,
             doi='', journal=JOURNAL, abbreviation=ABBREVIATION, vernacular='', kind='pubmed crossref'):
    return SimpleNamespace(pages=pages, title=title, authors=authors, issue=issue, volume=volume, year=year, journal=journal,
                           doi=doi or f'10.5555/jem.{volume}.{pages}', abbreviation=abbreviation, vernacular=vernacular, kind=kind)


#: An ordinary volume: page numbers run on from issue to issue.
VOLUME = [
    _article('1-9', 'Sprocket wear in pretend clinics', ('Loe C',), '1'),
    _article('10-60', 'Bolt loosening in invented hospitals', ('Koe D',), '1'),
    _article('61-144', 'Ratchet noise at a fictional institute', ('Hoe E',), '1'),
    _article('145-152', 'Widget imaging', ('Doe J', 'Roe K'), '2'),
    _article('153-294', 'Lever fatigue in imagined patients', ('Boe F',), '2'),
    _article('295-305'),
    _article('306-311', 'Pulley torque in made-up cohorts', ('Coe G',), '3'),
]
REPEATING = [
    _article(pages, title, authors, issue) for issue, pages, title, authors in (
        ('1', '1-9', 'Sprocket wear in pretend clinics', ('Loe C',)), ('1', '10-25', 'Bolt loosening', ('Koe D',)),
        ('2', '1-12', 'Ratchet noise', ('Hoe E',)), ('2', '13-30', 'Lever fatigue in imagined patients', ('Boe F',)),
        ('3', '2-8', 'Pulley torque', ('Coe G',)))]


class _Answer:
    def __init__(self, payload=None, status=200):
        self.status_code, self._payload, self.headers = status, payload, {}

    def json(self):
        return self._payload


class _Index:
    """Both services over one list of articles."""

    def __init__(self, articles, fails=()):
        self.articles, self.fails, self.requests = list(articles), set(fails), []

    def get(self, url, params=None, **_kwargs):
        params = dict(params or {})
        self.requests.append((url, params))
        source = 'pubmed' if 'eutils' in url else 'crossref'
        if source in self.fails:
            return _Answer({}, 503)
        held = [article for article in self.articles if source in article.kind]
        if 'esearch' in url:
            found = [str(self.articles.index(article) + 1) for article in held if self._matches(article, params['term'])]
            return _Answer({'esearchresult': {'count': str(len(found)), 'idlist': found}})
        if 'esummary' in url:
            return _Answer({'result': {'uids': params['id'].split(','), **{
                uid: self._summary(uid) for uid in params['id'].split(',')}}})
        doi = re.match(r'https://api\.crossref\.org/works/(.+)', url)
        if doi:
            work = next((article for article in held if article.doi == doi.group(1)), None)
            return _Answer({'message': self._work(work)}) if work else _Answer({}, 404)
        return _Answer({'message': {'total-results': len(held), 'items': [self._work(article) for article in held]}})

    @staticmethod
    def _matches(article, term):
        for value, field in re.findall(r'"?([^"\[]+)"?\[(\w+)\]', term.replace(' AND ', '|')):
            value = value.strip('|').lower()
            years = [int(year) for year in value.split(':')] if field == 'dp' else []
            if not {'journal': lambda: value in (article.journal.lower(), article.abbreviation.lower()),
                    'vi': lambda: value == article.volume, 'pg': lambda: value == re.split('-', article.pages)[0].lower(),
                    'dp': lambda: years[0] <= article.year <= years[-1],
                    '1au': lambda: article.authors[0].lower().startswith(value)}.get(field, lambda: False)():
                return False
        return True

    def _summary(self, uid):
        article = self.articles[int(uid) - 1]
        return {'uid': uid, 'title': f'{article.title}.', 'vernaculartitle': article.vernacular, 'source': article.abbreviation,
                'fulljournalname': article.journal, 'volume': article.volume, 'issue': article.issue, 'pages': article.pages,
                'pubdate': str(article.year), 'authors': [{'name': name, 'authtype': 'Author'} for name in article.authors],
                'articleids': [{'idtype': 'doi', 'value': article.doi}]}

    @staticmethod
    def _work(article):
        return {'DOI': article.doi, 'title': [article.title], 'container-title': [article.journal],
                'short-container-title': [article.abbreviation], 'volume': article.volume, 'issue': article.issue,
                'page': article.pages, 'ISSN': ['1234-5678'], 'issued': {'date-parts': [[article.year]]},
                'author': [{'family': name.split()[0], 'given': name.split()[1]} for name in article.authors]}


@pytest.fixture(autouse=True)
def _lookups_on(monkeypatch):
    monkeypatch.setattr(pc.PlaceChecker, 'check', PLACE_CHECK)
    monkeypatch.setattr('refchecker.utils.http_throttle.HOST_THROTTLE.wait', lambda *_args: 0)
    monkeypatch.setattr('time.sleep', lambda *_args: None)
    monkeypatch.setattr('refchecker.utils.doi_utils.doi_is_unregistered', lambda doi: 'nowhere' in doi)


def _pubmed(index):
    pubmed = PubMedReferenceChecker()
    pubmed.session = index
    return pubmed


def _find(raw, articles=VOLUME, fails=(), index=None, **options):
    index = index or _Index(articles, fails)
    reference = parse_citation_string(raw) if isinstance(raw, str) else raw
    checker = options.pop('checker', None) or pc.PlaceChecker(session=index)
    return checker.check(reference, pubmed=_pubmed(index), **options)


OTHER = 'Noe Z. Barriers of the moon. J Example Med 2020;12(3):300-309.'


# ---------------------------------------------------------------------------
# The four examples of the feedback
# ---------------------------------------------------------------------------

def test_a_citation_without_volume_page_and_doi_cannot_be_tested():
    index = _Index(VOLUME)
    found = _find('Doe J (2021) Imaging of the left widget. J Example Med', index=index)
    assert (found['place_testable'], found['place_missing_fields']) == (False, ['volume', 'first_page', 'doi'])
    assert found['place_result'] == 'not_checkable' and not found['place_text'] and not index.requests


def test_a_real_work_by_the_first_author_in_the_volume_is_a_hint():
    found = _find('Doe J. Widget repair outcomes. J Example Med 2020;12:300-309.')
    assert found['author_near_miss'] == 'found' and found['author_near_miss_count'] == 1
    assert (found['author_near_miss_title'], found['author_near_miss_pages'], found['author_near_miss_doi']) == (
        'Widget imaging', '145-152', '10.5555/jem.12.145-152')
    assert found['author_near_miss_text'].endswith('This is a hint, not a match.')
    assert found['place_result'] == 'other_work' and found['place_supplement_not_excluded']


def test_a_page_that_belongs_to_another_article():
    found = _find(OTHER)
    assert (found['place_result'], found['place_page_reason'], found['author_near_miss']) == ('other_work', 'page_taken', 'none')
    assert found['place_text'] == ('Page 300 of volume 12 belongs to another article: \u201cGadget calibration in imaginary wards\u201d '
                                   '(pages 295-305, doi:10.5555/jem.12.295-305).')
    assert found['place_supplement_not_excluded'] is False  # the issue numbers agree
    without_issue = _find(OTHER.replace('(3)', ''))
    assert without_issue['place_result'] == 'other_work' and without_issue['place_supplement_not_excluded']
    assert without_issue['place_text'].endswith(
        'The citation does not say which issue, and a supplement with its own page numbers is not excluded.')


@pytest.mark.parametrize('doi, page, result, combined, words', [
    ('10.5555/jem.12.145-152', '300-309', 'other_work', 'other_work', 'belongs to another work: \u201cWidget imaging\u201d'),
    ('10.5555/nowhere.1', '300-309', 'not_registered', 'other_work', 'is not registered at doi.org'),
    ('10.5555/nowhere.1', '900-909', 'not_registered', 'not_registered', 'may be a typing error'),
    ('10.5555/somewhere.1', '900-909', 'nothing_indexed', 'nothing_indexed', ''),
])
def test_the_printed_doi_is_looked_up_as_well(doi, page, result, combined, words):
    found = _find(OTHER.replace('300-309', page)[:-1] + f'. doi:{doi}')
    assert (found['place_doi_result'], found['place_result']) == (result, combined)
    assert words in found['place_text']


def test_page_and_doi_that_disagree_are_mixed():
    raw = 'Poe A. Gadget calibration in imaginary wards. J Example Med 2020;12(3):295-305. doi:10.5555/jem.12.61-144'
    found = _find(raw)
    assert (found['place_page_result'], found['place_doi_result'], found['place_result']) == ('cited_work', 'other_work', 'mixed')


# ---------------------------------------------------------------------------
# "Another article" must be true
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('cited, articles, result, reason', [
    # Page numbers repeat, and no issue is cited.
    (OTHER.replace('(3):300-309', ':3-8'), REPEATING, 'ambiguous', 'pages_repeat'),
    # One article fits, but the volume counts each issue from page 1.
    (OTHER.replace('(3):300-309', ':26-29'), REPEATING, 'ambiguous', 'pages_repeat'),
    # The cited issue decides.
    (OTHER.replace('(3):300-309', '(2):3-8'), REPEATING, 'other_work', 'page_taken'),
    # Issue 3 lists nothing there, whatever the other issues hold.
    (OTHER.replace('300-309', '20-25'), REPEATING, 'nothing_indexed', 'page_not_listed'),
    # Continuous pages, but the citation gives another issue.
    (OTHER.replace('(3)', '(4)'), VOLUME, 'unclear', 'other_issue'),
    # The article ends on the cited page: another one may begin there.
    (OTHER.replace('300-309', '305-309'), VOLUME[:-1], 'unclear', 'page_shared'),
    # It begins there, but the citation does not say how long the cited work is.
    (OTHER.replace('300-309', '295'), VOLUME, 'unclear', 'same_first_page'),
    (OTHER.replace('300-309', '300'), VOLUME, 'other_work', 'page_taken'),
    # A one-page item shares its page with others.
    (OTHER.replace('300-309', '312-314'), VOLUME + [_article('312')], 'unclear', 'page_shared'),
    # Too few articles listed to know how the volume counts its pages.
    (OTHER.replace('(3)', ''), VOLUME[5:6], 'unclear', 'issue_not_cited'),
    # Same first author, a co-author in common, a spelling variant.
    (OTHER.replace('Noe Z', 'Poe A'), VOLUME, 'unclear', 'same_first_author'),
    (OTHER.replace('Noe Z', 'Noe Z, Moe B'), VOLUME, 'unclear', 'shared_author'),
    (OTHER.replace('Noe Z', 'Alderssen Z'), [_article('295-305', authors=('Alderson Z',))], 'unclear', 'shared_author'),
    # The same nouns in another order.
    (OTHER.replace('Barriers of the moon', 'Imaginary wards and the calibration of gadgets'), VOLUME, 'unclear', 'similar_title'),
    # A volume of other years: the volume or the year is wrong.
    (OTHER.replace('2020;', '2011;'), VOLUME, 'unclear', 'other_year'),
    # Supplements and what they hold.
    (OTHER.replace('(3)', '(Suppl 1)'), VOLUME, 'not_checkable', 'supplement'),
    (OTHER.replace('300-309', 'S300'), VOLUME, 'not_checkable', 'supplement'),
    (OTHER, [_article('295-305', issue='3 Suppl')], 'unclear', 'supplement'),
    # E-locators are single numbers, zeros included.
    (OTHER.replace('300-309', 'e0123'), [_article('e0123')], 'other_work', 'page_taken'),
    (OTHER.replace('300-309', 'e0123'), [_article('e123')], 'other_work', 'page_taken'),
    # Without the issue, a small one may stand in each issue.
    (OTHER.replace('(3):300-309', ':e1'), [_article('e1')], 'unclear', 'issue_not_cited'),
    (OTHER.replace('(3):300-309', ':e124'), [_article('e124')], 'other_work', 'page_taken'),
    (OTHER.replace('300-309', 'e0123'), [_article('123')], 'nothing_indexed', 'page_not_listed'),
    # Another journal whose name only starts the same.
    (OTHER, [_article('295-305', journal='Journal of Example Medical Genetics', abbreviation='J Example Med Genet')],
     'nothing_indexed', 'volume_not_listed'),
])
def test_boundaries(cited, articles, result, reason):
    found = _find(cited, articles)
    assert (found['place_page_result'], found['place_page_reason']) == (result, reason), found['place_text']
    assert ('belongs to another article' in found['place_text']) is (result == 'other_work')


def test_a_translated_title_is_the_cited_work_or_unclear():
    german = _article('295-305', '[Calibration of gadgets in imaginary wards]', ('Müller A',), vernacular='Eichung von Geräten in Traumstationen')
    by_original = _find('Müller A. Eichung von Geräten in Traumstationen. J Example Med 2020;12(3):295-305.', [german])
    assert by_original['place_page_result'] == 'cited_work'
    by_translation = _find('Mueller A. Adjusting devices on dream wards. J Example Med 2020;12(3):295-305.', [german])
    assert (by_translation['place_page_result'], by_translation['place_page_reason']) == ('unclear', 'same_first_author')
    cyrillic = _find({'title': 'Калибровка приборов', 'authors': ['Иванов А'], 'venue': ABBREVIATION, 'year': 2020, 'raw_text': '',
                      'cited_volume': '12', 'cited_issue': '3', 'cited_first_page': '295', 'cited_last_page': '305'})
    assert cyrillic['place_page_reason'] == 'other_script'


def test_a_group_author_or_a_lost_title_cannot_be_compared():
    group = _find({'title': 'Barriers of the moon', 'authors': ['The Moon Barrier Study Group'], 'venue': ABBREVIATION, 'year': 2020,
                   'volume': '12', 'number': '3', 'pages': '300--309', 'raw_text': ''})
    assert (group['place_page_result'], group['place_page_reason']) == ('unclear', 'authors_unknown')
    # The parse took other words for the title; the citation text holds the real one.
    reference = parse_citation_string('Poe A. Gadget calibration in imaginary wards. J Example Med 2020;12(3):295-305.')
    reference.update(title='on demand', authors=['Wards I'])
    assert _find(reference)['place_page_result'] == 'cited_work'


@pytest.mark.parametrize('raw, place', [
    ('Doe J. T. J Example Med. 2020 Mar;12(3):725-31.', ('12', '3', '', 725, 731, True)),
    ('Doe J, "T," J. Example Med., vol. 12, no. 3, pp. 300\u2013309, 2020.', ('12', '3', '', 300, 309, True)),
    ('Doe J. T. J Example Med 12 (2020) 300-309.', ('12', '', '', 300, 309, True)),
    ('Doe, J. (2020). T. Journal of Example Medicine, 12(3), 300-309.', ('12', '3', '', 300, 309, True)),
    ('Doe J. T. J Example Med 2020;12(Suppl 2):S45-S47.', ('12', 'Suppl 2', 'S', 45, 47, True)),
    ('Doe J. T. J Example Med 2020;12:e0123456.', ('12', '', 'E', 123456, 123456, False)),
])
def test_the_place_is_read_from_the_citation(raw, place):
    cited = pc.cited_place({'venue': 'J Example Med', 'raw_text': raw, 'year': 2020})
    assert (cited.volume, cited.issue, cited.page.prefix, cited.page.start, cited.page.end, cited.page.has_end) == place


@pytest.mark.parametrize('cited, found, fit', [
    ('J Example Med', JOURNAL, 'same'), ('J. Example Med.', JOURNAL, 'same'), ('Ann Surg', 'Annals of surgery', 'same'),
    ('Ann Surg', 'Annals of Surgical Oncology', ''), ('J Example Med', 'Journal of Example Medical Genetics', ''),
    ('J Bone Joint Surg', 'The Journal of bone and joint surgery. American volume', ''),
])
def test_journal_names(cited, found, fit):
    assert pc.journal_fit(cited, [found]) == fit


def test_several_articles_by_the_first_author_give_the_closest_title():
    extra = _article('70-75', 'Notes on sockets', ('Doe J',), '1')
    found = _find('Doe J. Imaging of a widget. J Example Med 2020;12(3):900-909.', VOLUME + [extra])
    assert (found['author_near_miss'], found['author_near_miss_count'], found['author_near_miss_title']) == ('several', 2, 'Widget imaging')
    other_initial = _find('Doe X. Imaging of a widget. J Example Med 2020;12(3):900-909.')
    assert other_initial['author_near_miss'] == 'none'


# ---------------------------------------------------------------------------
# Sources that fail, and cost
# ---------------------------------------------------------------------------

def test_a_failed_lookup_is_not_an_empty_place():
    empty = OTHER.replace('300-309', '900-909')
    assert _find(empty)['place_result'] == 'nothing_indexed'
    for fails in (['pubmed'], ['crossref'], ['pubmed', 'crossref']):
        found = _find(empty, fails=fails)
        assert (found['place_result'], found['author_near_miss'], found['place_text']) == ('lookup_failed', 'lookup_failed', '')
        assert [note['info_type'] for note in pc.notes(found)] == ['place_lookup_failed']
        assert pc.notes(found)[0]['info_details'].startswith(
            'No source answered in time, so the cited page and other articles by the first author could not be looked up.')
    assert _find(OTHER, fails=['pubmed'])['place_page_source'] == 'crossref'


def test_a_failing_source_is_paused_and_answers_are_kept():
    index = _Index(VOLUME, ['pubmed', 'crossref'])
    checker = pc.PlaceChecker(session=index)
    for number in range(20):
        _find(OTHER.replace('300-309', f'{900 + number}'), index=index, checker=checker)
    assert len(index.requests) == 2 * pc.FAILURES_BEFORE_PAUSE

    index = _Index(VOLUME)
    checker = pc.PlaceChecker(session=index)
    first = _find(OTHER, index=index, checker=checker)
    asked = len(index.requests)
    assert _find(OTHER, index=index, checker=checker) == first and len(index.requests) == asked <= 8


def test_a_busy_crossref_is_asked_once_more():
    index, waits = _Index(VOLUME), []
    answer = index.get

    def busy_once(url, params=None, **options):
        if 'crossref' in url and not waits:
            waits.append(url)
            return _Answer({}, 429)
        return answer(url, params, **options)
    index.get = busy_once
    assert _find(OTHER, index=index)['author_near_miss'] == 'none' and len(waits) == 1


def test_no_request_after_the_deadline_or_to_a_source_that_failed_before():
    index = _Index(VOLUME)
    assert _find(OTHER, index=index, deadline=0.0)['place_result'] == 'lookup_failed' and not index.requests
    _find(OTHER, index=index, unavailable=['pubmed'])
    assert not any('eutils' in url for url, _params in index.requests)


def test_the_locator_columns_do_not_ask_pubmed_again():
    index = _Index(VOLUME)
    checker = pc.PlaceChecker(session=index)
    _find(OTHER, index=index, checker=checker)
    asked = sum('eutils' in url for url, _params in index.requests)
    locator = LocatorChecker(pubmed=checker.remembering(_pubmed(index)), use_crossref=False)
    monkey = PLACE_LOOKUP.__get__(locator)
    assert [record['title'] for record in monkey(ABBREVIATION, '12', '300')] == [VOLUME[5].title]
    assert sum('eutils' in url for url, _params in index.requests) == asked


# ---------------------------------------------------------------------------
# Every path
# ---------------------------------------------------------------------------

RAWS = [OTHER, 'Doe J. Widget repair outcomes. J Example Med 2020;12:300-309.',
        'Doe J (2021) Imaging of the left widget. J Example Med', OTHER.replace('300-309', '900-909')]


def _checker(index):
    checker = _hybrid(semantic_scholar=_NoMatch(), pubmed=_pubmed(index))
    checker._place_checker()._session = index
    return checker


def test_web_cli_and_bulk_show_the_same_note(monkeypatch, capsys):
    index = _Index(VOLUME)
    web, cli, bulk = _web(), _cli(), _cli()
    web.checker, cli.non_arxiv_checker, bulk.non_arxiv_checker = _checker(index), _checker(index), _checker(index)
    references = [parse_citation_string(raw) for raw in RAWS]
    bulk_pipeline._verify_bibliography_silent(bulk, PAPER, references, False, bulk_pipeline.BulkVerificationCache())
    for position, codes in enumerate((['cited_place'], ['cited_place', 'author_near_miss'], [], [])):
        result = web._check_reference_sync(parse_citation_string(RAWS[position]), position)
        errors, url, data = cli.verify_reference(PAPER, parse_citation_string(RAWS[position]))
        _reference, (bulk_errors, _url, _data), _cached = bulk._last_reference_results[position]
        assert result['status'] == 'unverified' and [note['code'] for note in result['reference_notes']] == codes
        assert result_remarks(errors)['reference_notes'] == result_remarks(bulk_errors)['reference_notes'] == result['reference_notes']
        assert hallucination_policy.count_raw_errors(errors) == (0, 0, 0)
    assert bulk.total_unverified_refs == 4 and not bulk.total_info_found
    sentence = 'Page 300 of volume 12 belongs to another article'
    assert sentence in bulk.errors[0]['notes'][0]
    result = web._check_reference_sync(parse_citation_string(OTHER), 0)
    assert f'Note: {sentence}' in serialize_check_to_markdown({'paper_title': 'Invented paper', 'results': [result]})
    errors, url, _data = cli.verify_reference(PAPER, parse_citation_string(OTHER))
    cli._display_non_unverified_errors(errors, False, True)
    assert sentence in capsys.readouterr().out


def test_the_note_never_reaches_the_hallucination_check():
    reference = parse_citation_string(OTHER)
    data, errors, url = _checker(_Index(VOLUME)).verify_reference(reference)
    assert data is None and any(is_note(error) for error in errors)
    without = [error for error in errors if not is_note(error)]
    entries = [hallucination_policy.build_hallucination_error_entry(list(found), dict(reference), verified_url='')
               for found in (errors, without)]
    assert entries[0] == entries[1]
    prompts = [build_assessment_prompt(entry) for entry in entries]
    assert prompts[0] == prompts[1] and 'belongs to another' not in str(prompts[0])


def test_a_verified_reference_is_not_looked_up(monkeypatch):
    index = _Index(VOLUME)
    find = Mock(side_effect=AssertionError('looked up'))
    data = {'title': 'Widget imaging', 'doi': '10.5555/jem.12.145-152', 'authors': [{'name': 'J Doe'}]}
    assert pc.remark_on_unmatched({'title': 'Widget imaging'}, data, [], find) == []
    row = rx.build_reference_row({}, 1, {'title': 'Widget imaging', 'doi': '10.5555/jem.12.145-152', 'raw_text': ''}, [], None, data,
                                 {}, find_place=find)
    assert (row['place_result'], row['place_doi_result'], row['place_page_result']) == ('cited_work', 'cited_work', 'not_checked')
    assert not index.requests


def test_a_broken_lookup_changes_nothing():
    errors = [{'error_type': 'unverified', 'error_details': 'Paper not found by any checker'}]
    assert pc.remark_on_unmatched({'title': 'x'}, None, errors, Mock(side_effect=RuntimeError('boom'))) == errors


def test_an_identifier_of_another_work_leaves_the_page_to_be_looked_up():
    reference = parse_citation_string(OTHER[:-1] + '. doi:10.5555/jem.12.145-152')
    errors = [{'error_type': 'doi', 'error_details': "Cited DOI 10.5555/jem.12.145-152 belongs to a different work: 'Widget imaging'"}]
    index = _Index(VOLUME)
    found = pc.remark_on_unmatched(reference, {'title': 'Widget imaging'}, errors, lambda: _find(reference, index=index))
    assert found[0] == errors[0] and found[1]['info_details'].startswith('Page 300 of volume 12 belongs to another article')
    assert 'DOI' not in found[1]['info_details']  # the error says it


# ---------------------------------------------------------------------------
# Research export
# ---------------------------------------------------------------------------

def _row(raw, index, venue='Example Reviews'):
    reference = parse_citation_string(raw)
    data, errors, url = _checker(index).verify_reference(reference)
    return rx.build_reference_row({'paper_id': 'p', 'paper_venue': venue}, 1, reference, errors, url, data, reference['_source_trace'])


def test_columns_are_added_and_no_old_one_changes(monkeypatch):
    row = _row(OTHER, _Index(VOLUME))
    assert rx.REFERENCE_COLUMNS[-len(pc.PLACE_COLUMNS):] == pc.PLACE_COLUMNS and set(pc.PLACE_COLUMNS) <= set(row)
    assert rx.REFERENCE_COLUMNS[-len(pc.PLACE_COLUMNS) - 1] == 'checked_at'
    assert (row['place_result'], row['place_page_title']) == ('other_work', 'Gadget calibration in imaginary wards')
    monkeypatch.setattr(pc.PlaceChecker, 'check', Mock(side_effect=RuntimeError('off')))
    before = _row(OTHER, _Index(VOLUME))
    ignored = set(pc.PLACE_COLUMNS) | {'checked_at'}
    assert {key: value for key, value in row.items() if key not in ignored} == {
        key: value for key, value in before.items() if key not in ignored}


def test_a_finding_of_a_cached_result_is_used_for_the_same_place_only():
    index = _Index(VOLUME)
    reference = parse_citation_string(OTHER)
    _data, errors, _url = _checker(index).verify_reference(reference)
    elsewhere = parse_citation_string(OTHER.replace('300-309', '900-909'))
    find = Mock(return_value=dict(pc.empty_columns(elsewhere), place_result='nothing_indexed'))
    assert pc.columns_for(reference, reference['_source_trace'], None, errors, find)['place_result'] == 'other_work' and not find.called
    assert pc.columns_for(elsewhere, reference['_source_trace'], None, errors, find)['place_result'] == 'nothing_indexed'


def test_counts_per_journal(tmp_path):
    index = _Index(VOLUME)
    rows = [_row(raw, index) for raw in RAWS] + [{'ref_venue': 'written by an older version', 'reference_type': 'article'}]
    table = {(entry['journal_role'], entry['journal']): entry for entry in rx.build_summary([], rows)['place_testability_by_journal']}
    assert set(table) == {('citing', 'Example Reviews'), ('cited', 'J Example Med')}
    entry = table['cited', 'J Example Med']
    assert (entry['n_references'], entry['n_testable'], entry['n_not_testable'], entry['n_missing_volume'], entry['n_missing_doi']) == (
        4, 3, 1, 1, 4)
    assert (entry['n_unmatched_other_work'], entry['n_unmatched_nothing_indexed'], entry['n_unmatched_not_checkable'],
            entry['n_author_near_miss']) == (2, 1, 1, 1)
    export = rx.ResearchExport(str(tmp_path / 'run'))
    export.write_paper({'input_spec': 's', 'status': 'ok'}, [dict(row, input_spec='s') for row in rows[:4]])
    export.finalize()
    with open(export.journals_csv, newline='', encoding='utf-8') as handle:
        assert [line['n_testable'] for line in csv.DictReader(handle)] == ['3', '3']


def test_a_vancouver_first_author_agrees_in_the_near_miss_columns():
    agree, conflict = rx._field_agreement({'authors': ['Doe JA'], 'raw_text': ''}, {'authors': ['J. A. Doe']}, None)
    assert (agree, conflict) == (['first_author'], [])


def test_authors_in_another_script_are_not_called_other_people():
    """An English title over names in their own script: Li Ming may be the author of the record."""
    from refchecker.core.place_check import UNCLEAR, compare_work
    record = {'title': 'Gadget calibration in imaginary wards', 'authors': ['Li, Ming']}
    reference = {'title': 'Invented shunts of the far north and their fictional barriers', 'authors': ['\u674e \u660e'], 'raw_text': ''}
    assert compare_work(reference, record) == (UNCLEAR, 'other_script')


def test_a_result_with_an_unanswered_place_lookup_is_not_reused():
    from refchecker.core.reference_status import lookup_incomplete
    assert lookup_incomplete({'reference_notes': [{'code': 'place_lookup_failed', 'text': ''}]})
    assert not lookup_incomplete({'reference_notes': [{'code': 'cited_place', 'text': ''}]})


def test_the_cli_and_bulk_runs_look_up_the_place_after_a_slow_search(monkeypatch):
    """Only the web app gives up on a reference after 90 seconds, so only it needs the early limit."""
    from refchecker.checkers.enhanced_hybrid_checker import EnhancedHybridReferenceChecker
    from refchecker.core.refchecker import ArxivReferenceChecker
    given = []
    monkeypatch.setattr(pc.PlaceChecker, 'check', lambda _self, _ref, **options: given.append(options['deadline']) or {})
    EnhancedHybridReferenceChecker().find_cited_place({}, 100.0)
    ArxivReferenceChecker(llm_config={'disabled': True}).non_arxiv_checker.find_cited_place({}, 100.0)
    assert given == [100.0 + pc.LATEST_START, None]
