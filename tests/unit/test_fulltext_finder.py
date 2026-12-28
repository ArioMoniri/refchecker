"""The open-access cascade: order, outcomes, safety and what is kept of each file."""

import hashlib
import io
import json
import zipfile

import pytest
import requests

from tests.fixtures.curator_fakes import (
    DOI, FILLER, TITLE, FakeResponse, FakeSession, json_response, make_jats, make_pdf, make_xlsx, openalex_work, query,
)
from refchecker.retrieval import FinderOptions, UploadedFile, find_full_text, models as m
from refchecker.retrieval import identify, jats, pdftext, sheets
from refchecker.retrieval.fetch import Fetcher, FetchError, ResponseCache
from refchecker.utils.http_throttle import HOST_THROTTLE

pytest.importorskip('pymupdf')

BUCKET = 'https://pmc-oa-opendata.s3.amazonaws.com/'
OPENALEX = 'https://api.openalex.org/works/'
EPMC = 'https://www.ebi.ac.uk/europepmc/webservices/rest/'


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(HOST_THROTTLE, 'sleep', lambda _seconds: None)
    monkeypatch.setattr('refchecker.utils.arxiv_rate_limiter.ArXivRateLimiter.wait', lambda self: None)
    HOST_THROTTLE.reset()
    yield
    HOST_THROTTLE.reset()


def fetcher(session, **values):
    values.setdefault('validate', lambda url: url)
    return Fetcher(session=session, sleep=lambda _seconds: None, **values)


def find(spec, routes, *, options=None, uploads=(), **values):
    session = FakeSession(routes)
    result = find_full_text(spec, options=options or FinderOptions(), uploads=uploads, fetcher=fetcher(session, **values))
    return result, session


def status(result, step):
    return next(item.status for item in result.trace if item.step == step)


def reason(result, step):
    return next(item.reason for item in result.trace if item.step == step)


def pmc_routes(pmcid='PMC9990001', xml=None, pdf=None, media=None, version=1, **meta):
    routes = {}
    record = {'pmcid': pmcid, 'version': version, 'license_code': 'CC BY', 'is_pmc_openaccess': True,
              'is_manuscript': False, 'is_retracted': False, 'media_urls': [], **meta}
    prefix = f'{pmcid}.{version}/'
    for key, name, data in (('xml_url', f'{pmcid}.{version}.xml', xml), ('pdf_url', f'{pmcid}.{version}.pdf', pdf)):
        if data is not None:
            record[key] = f's3://pmc-oa-opendata/{prefix}{name}?md5={hashlib.md5(data).hexdigest()}'
            routes[f'{BUCKET}{prefix}{name}'] = FakeResponse(200, data)
    for name, data in (media or {}).items():
        record['media_urls'].append(f's3://pmc-oa-opendata/{prefix}{name}?md5={hashlib.md5(data).hexdigest()}')
        routes[f'{BUCKET}{prefix}{name}'] = FakeResponse(200, data)
    routes[f'{BUCKET}?list-type'] = FakeResponse(
        200, f'<ListBucketResult xmlns="x"><CommonPrefixes><Prefix>{prefix}</Prefix></CommonPrefixes></ListBucketResult>')
    routes[f'{BUCKET}metadata/{pmcid}.{version}.json'] = json_response(record)
    return routes


# --- identifiers -----------------------------------------------------------

@pytest.mark.parametrize('spec, field, value', [
    ('10.5555/Example.1', 'doi', '10.5555/example.1'),
    ('https://doi.org/10.5555/example.1', 'doi', '10.5555/example.1'),
    ('PMC9990001', 'pmcid', 'PMC9990001'),
    ('pmid:99900011', 'pmid', '99900011'),
    ('2101.00001v2', 'arxiv_id', '2101.00001v2'),
    ('https://arxiv.org/abs/2101.00001', 'arxiv_id', '2101.00001'),
    ('https://www.biorxiv.org/content/10.5555/2021.01.02.123456v2.full.pdf', 'doi', '10.5555/2021.01.02.123456'),
    ('https://journal.example/doi/full/10.5555/example.1', 'doi', '10.5555/example.1'),
])
def test_identifiers_are_read_from_one_line(spec, field, value):
    assert getattr(identify.parse_spec(spec), field) == value


def test_title_line_keeps_author_and_year():
    ids = identify.parse_spec('A synthetic study of things | Roe | 2021')
    assert (ids.title, ids.authors, ids.year) == ('A synthetic study of things', ['Roe'], 2021)
    assert identify.parse_spec('A synthetic study of things (2020)').year == 2020


def test_a_line_that_is_nothing_is_reported():
    result, session = find('xyz', {})
    assert result.status == m.RESULT_INVALID and not session.calls


def test_doi_and_pmid_of_different_works_stop_the_paper():
    routes = {'https://pmc.ncbi.nlm.nih.gov/tools/idconv': json_response(
        {'records': [{'pmid': '99900011', 'doi': '10.5555/other', 'pmcid': 'PMC9990002'}]})}
    result, session = find(f'doi:{DOI} pmid:99900011', routes)
    assert result.status == m.RESULT_CONFLICT
    assert '10.5555/other' in result.message
    assert not session.asked('arxiv.org') and not session.asked('europepmc')


def test_title_alone_is_a_candidate_not_a_match():
    item = {'title': [TITLE], 'DOI': DOI, 'author': [{'given': 'Jane', 'family': 'Roe'}], 'issued': {'date-parts': [[2021]]}}
    routes = {'https://api.crossref.org/works': json_response({'message': {'items': [item]}}),
              'https://api.openalex.org/works': json_response({'results': []})}
    result, _session = find(TITLE, routes)
    assert result.status == m.RESULT_NEEDS_CONFIRMATION
    assert result.document is None
    assert result.candidates[0]['spec'] == f'doi:{DOI}'
    wrong_author, _session = find(f'{TITLE} | Doe | 2021', routes)
    assert wrong_author.status == m.RESULT_NEEDS_CONFIRMATION


def test_title_with_author_and_year_is_matched():
    item = {'title': [TITLE.upper()], 'DOI': DOI, 'author': [{'given': 'Jane', 'family': 'Roe'}],
            'issued': {'date-parts': [[2021]]}}
    pdf = make_pdf(['Body.'])
    routes = {'https://api.crossref.org/works?': json_response({'message': {'items': [item]}}),
              OPENALEX: json_response(openalex_work(open_access={'is_oa': True}, best_oa_location={
                  'pdf_url': 'https://repo.example/a.pdf', 'license': 'cc-by', 'version': 'acceptedVersion'})),
              'https://repo.example/a.pdf': FakeResponse(200, pdf)}
    result, _session = find(f'{TITLE} | Jane Roe | 2021', routes)
    assert result.status == m.RESULT_FOUND
    assert result.document.main_file().version == 'accepted'


# --- each source -----------------------------------------------------------

def test_arxiv_pdf_is_found_first_and_labelled_a_preprint():
    pdf = make_pdf(['arXiv:2101.00001v2  [q-bio] 2 Jan 2021'], doi='')
    routes = {'https://arxiv.org/pdf/2101.00001': FakeResponse(200, pdf),
              OPENALEX: json_response(openalex_work())}
    result, session = find('2101.00001', routes)
    main = result.document.main_file()
    assert result.status == m.RESULT_FOUND and main.source == 'arXiv'
    assert main.version == 'preprint'
    assert 'v2' in main.version_note and DOI in main.version_note
    assert main.identity_check == 'matched_identifier'
    assert main.license == ''
    steps = [item.step for item in result.trace]
    assert steps == ['upload', 'arxiv', 'pmc_xml', 'pmc_pdf', 'europe_pmc', 'unpaywall', 'openalex', 'biorxiv', 'publisher']
    assert all(item.status == m.SKIPPED and item.reason for item in result.trace if item.step != 'arxiv')
    assert not session.asked('amazonaws')


def test_pmc_xml_gives_sections_licence_and_supplements():
    book = make_xlsx({'Doses': [['Arm', 'Dose (mg)'], ['A', 1.5]]})
    body = ('<sec><title>Results</title><p>Mean dose was 5 mg.</p></sec>'
            '<supplementary-material xlink:href="s1.xlsx"><label>S1</label></supplementary-material>'
            '<supplementary-material xlink:href="movie.mp4"/><supplementary-material xlink:href="s2.csv"/>')
    routes = pmc_routes(xml=make_jats(body), media={'s1.xlsx': book})
    result, _session = find('PMC9990001', routes)
    document = result.document
    main = document.main_file()
    assert (main.kind, main.license, main.license_source, main.version) == ('jats', 'CC BY', 'PubMed Central', 'published')
    assert any(block.section == 'Results' and '5 mg' in block.text for block in document.blocks)
    assert all(block.page is None for block in document.blocks)
    states = {item.name: item.status for item in document.supplements}
    assert states == {'s1.xlsx': 'fetched', 'movie.mp4': 'unsupported_type', 's2.csv': 'not_open'}
    assert any('2 of 3 supplementary files were not read' in warning for warning in document.warnings)
    assert any(block.sheet == 'Doses' for block in document.blocks)
    assert set(result.contents) == {item.file_id for item in document.files}


def test_supplements_can_be_switched_off_and_are_still_listed():
    routes = pmc_routes(xml=make_jats('<supplementary-material xlink:href="s1.csv"/>'), media={'s1.csv': b'a,b\n1,2\n'})
    result, session = find('PMC9990001', routes, options=FinderOptions(supplements=False))
    assert [item.status for item in result.document.supplements] == ['not_requested']
    assert not session.asked('s1.csv')


def test_pmc_uses_the_newest_version_that_exists():
    routes = pmc_routes(pmcid='PMC9990001', xml=make_jats('<p>x</p>'), version=2)
    result, session = find('PMC9990001', routes)
    assert result.status == m.RESULT_FOUND
    assert query(session.asked('list-type')[0])['prefix'] == 'PMC9990001.'
    assert not session.asked('PMC9990001.1')


def test_pmc_checksum_mismatch_is_not_used():
    routes = pmc_routes(xml=make_jats('<p>x</p>'))
    key = next(url for url in routes if url.endswith('.xml'))
    routes[key] = FakeResponse(200, make_jats('<p>changed</p>'))
    result, _session = find('PMC9990001', routes)
    assert status(result, 'pmc_xml') == m.UNAVAILABLE and 'checksum' in reason(result, 'pmc_xml')
    assert result.status == m.RESULT_COULD_NOT_CHECK
    assert '1 source did not give an answer' in result.message


def test_abstract_only_xml_is_not_full_text():
    routes = pmc_routes(xml=make_jats('', filler=False))
    result, _session = find('PMC9990001', routes)
    assert status(result, 'pmc_xml') == m.NO_FULL_TEXT


def test_europe_pmc_only_uses_open_access_records():
    record = {'id': '1', 'source': 'MED', 'pmcid': 'PMC9990001', 'isOpenAccess': 'N'}
    routes = {EPMC + 'search': json_response({'resultList': {'result': [record]}})}
    result, session = find(DOI, routes)
    assert status(result, 'europe_pmc') == m.NOT_OPEN_ACCESS
    assert not session.asked('fullTextXML')
    record.update(isOpenAccess='Y', license='cc by')
    routes[EPMC + 'search'] = json_response({'resultList': {'result': [record]}})
    routes[EPMC + 'PMC9990001/fullTextXML'] = FakeResponse(200, make_jats('<p>x</p>'))
    result, _session = find(DOI, routes)
    assert result.document.main_file().source == 'Europe PMC'


def test_unpaywall_needs_the_users_email_and_never_shows_it():
    result, session = find(DOI, {OPENALEX: json_response(openalex_work())})
    assert status(result, 'unpaywall') == m.SKIPPED and reason(result, 'unpaywall') == 'no contact e-mail set'
    assert not session.asked('unpaywall')

    email = 'someone@example.org'
    routes = {'https://api.unpaywall.org/v2/': json_response({'is_oa': False})}
    result, session = find(DOI, routes, options=FinderOptions(contact_email=email), contact_email=email)
    assert query(session.asked('unpaywall')[0])['email'] == email
    assert status(result, 'unpaywall') == m.NOT_OPEN_ACCESS
    assert email not in json.dumps(result.to_dict()) and 'someone' not in json.dumps(result.to_dict())


def test_openalex_tries_other_copies_when_one_is_refused():
    pdf = make_pdf(['Body.'])
    work = openalex_work(open_access={'is_oa': True}, locations=[
        {'is_oa': True, 'pdf_url': 'https://one.example/a.pdf', 'version': 'publishedVersion'},
        {'is_oa': True, 'pdf_url': 'https://two.example/a.pdf', 'version': 'submittedVersion', 'license': None}])
    routes = {OPENALEX: json_response(work), 'https://one.example/': FakeResponse(403, 'no'),
              'https://two.example/': FakeResponse(200, pdf)}
    result, session = find(DOI, routes)
    main = result.document.main_file()
    assert main.version == 'preprint' and 'may differ' in main.version_note and main.license == ''
    assert len(session.asked('one.example')) == 1


def test_biorxiv_uses_the_newest_version():
    doi = '10.5555/2021.01.02.123456'
    pdf = make_pdf(['Body.'], doi=doi)
    record = {'collection': [{'version': '1', 'license': 'cc_no', 'title': TITLE},
                             {'version': '2', 'license': 'cc_by', 'title': TITLE}]}
    routes = {'https://api.biorxiv.org/details/biorxiv/': json_response(record),
              f'https://www.biorxiv.org/content/{doi}v2.full.pdf': FakeResponse(200, pdf)}
    result, _session = find(doi, routes)
    main = result.document.main_file()
    assert (main.source, main.version, main.license) == ('bioRxiv', 'preprint', 'cc_by')
    assert 'version 2' in main.version_note


def test_publisher_is_asked_only_when_open_access_is_stated():
    result, session = find(DOI, {OPENALEX: json_response(openalex_work())})
    assert status(result, 'publisher') == m.SKIPPED
    pdf = make_pdf(['Body.'])
    routes = {OPENALEX: json_response(openalex_work(open_access={'is_oa': True})),
              'https://api.crossref.org/works/': json_response({'message': {'link': [
                  {'URL': 'https://pub.example/a.pdf', 'content-type': 'application/pdf', 'content-version': 'vor'}]}}),
              'https://pub.example/a.pdf': FakeResponse(200, pdf)}
    result, _session = find(DOI, routes)
    assert result.document.main_file().source == 'Publisher'
    assert result.document.main_file().version == 'published'


def test_preprint_doi_does_not_take_the_journal_articles_identifiers():
    doi = '10.5555/2021.01.02.123456'
    work = openalex_work(doi='https://doi.org/10.5555/journal.1', ids={'pmcid': 'PMC9990001', 'pmid': '99900011'})
    ids = identify.parse_spec(doi)
    identify.absorb_openalex(ids, work)
    assert (ids.doi, ids.pmid, ids.pmcid) == (doi, '', '')


# --- what a miss means -----------------------------------------------------

@pytest.mark.parametrize('body', ['"x"', '[]', 'null', '5', '{"message": "x", "resultList": "x", "results": "x", "open_access": "x", '
                                  '"collection": "x", "records": "x", "authorships": "x", "is_oa": true, "oa_locations": 5}'])
@pytest.mark.parametrize('spec', [DOI, 'PMC9990001', 'A synthetic title | Roe | 2021', '10.5555/2021.01.02.123456'])
def test_an_answer_in_an_unexpected_form_does_not_end_the_search(spec, body):
    answer = FakeResponse(200, body, {'Content-Type': 'application/json'})
    result, _session = find(spec, {'https://': answer}, options=FinderOptions(contact_email='someone@example.org'))
    assert result.status == 'could_not_check'


def test_later_sources_are_asked_after_an_unusable_answer():
    pdf = make_pdf(['Two arms were treated.'])
    record = {'is_oa': True, 'best_oa_location': {'url_for_pdf': 'https://repo.example/a.pdf'}}
    result, _session = find(DOI, {OPENALEX: FakeResponse(200, '"x"'), EPMC: FakeResponse(200, '"x"'),
                                  'https://api.unpaywall.org/v2/': json_response(record),
                                  'https://repo.example/': FakeResponse(200, pdf)}, options=FinderOptions(contact_email='someone@example.org'))
    assert result.status == 'found'
    assert [step.status for step in result.trace if step.step == 'europe_pmc'] == ['unavailable']


def test_a_miss_and_no_answer_are_different_results():
    result, _session = find(DOI, {EPMC: json_response({'resultList': {'result': []}})})
    assert result.status == m.RESULT_NOT_FOUND
    assert 'No record of this identifier in the sources tried (2)' in result.message
    down, _session = find(DOI, {EPMC: FakeResponse(503)})
    assert down.status == m.RESULT_COULD_NOT_CHECK
    assert 'An open copy may exist' in down.message
    for message in (result.message, down.message):
        assert 'exists' not in message


@pytest.mark.parametrize('response, expected', [
    (FakeResponse(401), m.PAYWALLED), (FakeResponse(402), m.PAYWALLED), (FakeResponse(403, 'no'), m.REFUSED),
    (FakeResponse(403, '<title>Just a moment...</title>'), m.BOT_CHECK),
    (FakeResponse(200, '<html><body>Please complete the captcha</body></html>', {'Content-Type': 'application/pdf'}), m.BOT_CHECK),
    (FakeResponse(200, '<html>Purchase access to this article</html>', {'Content-Type': 'application/pdf'}), m.PAYWALLED),
    (FakeResponse(200, '<html>Cookie settings</html>'), m.WRONG_TYPE),
    (FakeResponse(404), m.NO_RECORD),
    (FakeResponse(200, make_pdf(['Other words.'], title='An entirely different synthetic article', doi='10.5555/zzz')),
     m.WRONG_DOCUMENT),
    (FakeResponse(200, make_pdf(['Abstract only.'], filler=False)), m.NO_FULL_TEXT),
    (FakeResponse(200, make_pdf(title='', doi='', filler=False, blank_pages=2)), m.UNREADABLE),
])
def test_outcomes_of_a_download_are_named_and_asked_once(response, expected):
    work = openalex_work(open_access={'is_oa': True}, best_oa_location={'pdf_url': 'https://repo.example/a.pdf'})
    result, session = find(DOI, {OPENALEX: json_response(work), 'https://repo.example/': response})
    assert status(result, 'openalex') == expected
    assert len(session.asked('repo.example')) == 1
    assert result.document is None


def test_rate_limits_and_outages_are_retried_then_reported():
    work = openalex_work(open_access={'is_oa': True}, best_oa_location={'pdf_url': 'https://repo.example/a.pdf'})
    pdf = make_pdf(['Body.'])
    waits = []
    session = FakeSession({OPENALEX: json_response(work), 'https://repo.example/': [
        FakeResponse(429, headers={'Retry-After': '7'}), FakeResponse(200, pdf)]})
    agent = Fetcher(session=session, validate=lambda url: url, sleep=waits.append)
    assert find_full_text(DOI, fetcher=agent).status == m.RESULT_FOUND
    assert waits == [7.0]
    result, session = find(DOI, {OPENALEX: json_response(work), 'https://repo.example/': FakeResponse(429)})
    assert status(result, 'openalex') == m.RATE_LIMITED and len(session.asked('repo.example')) == 3
    result, session = find(DOI, {OPENALEX: json_response(work), 'https://repo.example/': requests.exceptions.ReadTimeout()})
    assert status(result, 'openalex') == m.TIMEOUT


def test_the_tool_identifies_itself():
    _result, session = find(DOI, {})
    assert session.headers_seen and all(item['User-Agent'].startswith('RefChecker') for item in session.headers_seen)


# --- safety ----------------------------------------------------------------

@pytest.mark.parametrize('url', ['http://127.0.0.1/a.pdf', 'http://[::1]/a.pdf', 'http://169.254.169.254/x',
                                 'file:///etc/passwd', 'ftp://example.org/a', 'http://localhost/a'])
def test_non_public_addresses_are_never_asked(url):
    session = FakeSession({})
    with pytest.raises(FetchError) as error:
        Fetcher(session=session).get(url)
    assert error.value.status == m.ADDRESS_NOT_ALLOWED and not session.calls


def test_every_redirect_is_checked(monkeypatch):
    monkeypatch.setattr('socket.getaddrinfo', lambda host, port, **_k: [(2, 1, 6, '', ('93.184.216.34', port))])
    session = FakeSession({'https://repo.example/': FakeResponse(302, headers={'Location': 'http://127.0.0.1/secret'})})
    with pytest.raises(FetchError) as error:
        Fetcher(session=session).get('https://repo.example/a.pdf')
    assert error.value.status == m.ADDRESS_NOT_ALLOWED and len(session.calls) == 1


def test_a_name_that_changes_before_the_connection_is_refused(monkeypatch):
    for name in ('HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy', 'ALL_PROXY', 'all_proxy'):
        monkeypatch.delenv(name, raising=False)
    answers = [[(2, 1, 6, '', ('93.184.216.34', 80))], [(2, 1, 6, '', ('127.0.0.1', 80))]]
    monkeypatch.setattr('socket.getaddrinfo', lambda *_a, **_k: answers.pop(0) if len(answers) > 1 else answers[0])
    with pytest.raises(FetchError) as error:
        Fetcher().get('http://rebind.example/a.pdf')
    assert error.value.status == m.ADDRESS_NOT_ALLOWED


def test_a_body_over_the_limit_is_stopped_even_with_a_false_length():
    response = FakeResponse(200, b'%PDF-' + b'x' * 5000, {'Content-Length': '10'}, chunk=100)
    with pytest.raises(FetchError) as error:
        fetcher(FakeSession({'https://a.example/': response})).get('https://a.example/x', max_bytes=1000)
    assert error.value.status == m.TOO_LARGE and response.closed


def test_a_slow_body_is_stopped():
    now = [0.0]

    class Slow(FakeResponse):
        def iter_content(self, size):
            for _ in range(100):
                now[0] += 10
                yield b'x'

    agent = Fetcher(session=FakeSession({'https://a.example/': Slow()}), validate=lambda url: url,
                    sleep=lambda _s: None, clock=lambda: now[0], budget_seconds=60)
    with pytest.raises(FetchError) as error:
        agent.get('https://a.example/x', step_seconds=60)
    assert error.value.status == m.TIMEOUT


def test_xml_entities_are_refused_and_a_doctype_is_allowed():
    assert jats.parse_xml(make_jats('<p>x</p>')) is not None
    bomb = b'<?xml version="1.0"?><!DOCTYPE article [<!ENTITY a "b">]><article><body>&a;</body></article>'
    with pytest.raises(jats.NotJats):
        jats.parse_xml(bomb)


def test_supplement_archives_are_read_within_limits():
    def archive(members):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as handle:
            for name, data in members.items():
                handle.writestr(name, data)
        return buffer.getvalue()

    routes = pmc_routes(xml=make_jats('<supplementary-material xlink:href="s1.csv"/>'))
    url = EPMC + 'PMC9990001/supplementaryFiles'
    result, _session = find('PMC9990001', {**routes, url: FakeResponse(200, archive({'../s1.csv': b'a,b\n1,2\n'}))})
    assert result.document.supplements[0].status == 'not_open'
    result, _session = find('PMC9990001', {**routes, url: FakeResponse(200, archive({'x/s1.csv': b'a,b\n1,2\n'}))})
    assert result.document.supplements[0].status == 'fetched'
    with pytest.raises(sheets.UnsupportedSheet):
        sheets.check_zip(archive({'big': b'0' * 30_000_000}))
    with pytest.raises(sheets.UnsupportedSheet):
        sheets.check_zip(archive({str(i): b'' for i in range(5)}), max_members=4)


def test_failures_are_not_cached_and_contact_details_are_not_written(tmp_path):
    cache = ResponseCache(str(tmp_path))
    session = FakeSession({'https://api.crossref.org/': [FakeResponse(403, 'no'), json_response({'ok': 1})]})
    agent = fetcher(session, cache=cache, contact_email='someone@example.org')
    with pytest.raises(FetchError):
        agent.get('https://api.crossref.org/works/1')
    assert agent.get('https://api.crossref.org/works/1').cached is False
    assert agent.get('https://api.crossref.org/works/1').cached is True
    assert len(session.calls) == 2
    assert b'someone' not in b''.join(path.read_bytes() for path in tmp_path.iterdir())


# --- uploads and the text layer --------------------------------------------

def test_the_users_file_wins_and_nothing_is_asked():
    data = make_pdf(['Body.'])
    result, session = find('', {}, uploads=[UploadedFile('paper.pdf', data)])
    assert result.status == m.RESULT_FOUND and not session.calls
    assert result.document.main_file().file_id == hashlib.sha256(data).hexdigest()
    assert status(result, 'openalex') == m.SKIPPED


def identity(data, **ids):
    from refchecker.retrieval.documents import build_main, source_file
    return build_main(data, m.PaperIds(**{'doi': DOI, 'title': TITLE, **ids}), source_file(data, kind=''))


@pytest.mark.parametrize('values', [
    {'title': f'Comment on: {TITLE}', 'doi': '10.5555/other.9', 'paragraphs': [f'This letter is about https://doi.org/{DOI} by Roe.']},
    {'title': f'Reply to {TITLE}', 'doi': '10.5555/other.9'}, {'title': f'Erratum: {TITLE}', 'doi': '10.5555/other.9'},
    {'title': f'Retraction Note: {TITLE}'[:70], 'doi': '10.5555/other.9'},
    {'title': 'Another unrelated study of birds', 'doi': f'{DOI}b'}])
def test_another_work_about_the_paper_is_not_the_paper(values):
    title = values.pop('title')
    with pytest.raises(FetchError) as caught:
        identity(make_pdf(values.pop('paragraphs', None), title=title, **values), title=TITLE[:45])
    assert caught.value.status == m.WRONG_DOCUMENT


def test_the_paper_itself_is_recognised():
    assert identity(make_pdf()).files[0].identity_check == 'matched_identifier'
    assert identity(make_pdf([f'Supplement: https://doi.org/{DOI}/s1.'])).files[0].identity_check == 'matched_identifier'
    preprint = identity(make_pdf(doi='10.5555/preprint.7'))
    assert preprint.files[0].identity_check == 'matched_title'
    assert any('10.5555/preprint.7' in warning for warning in preprint.warnings)


def test_every_identifier_in_the_xml_must_agree():
    from refchecker.retrieval.documents import jats_identity
    ids = m.PaperIds(doi=DOI, pmid='111', title=TITLE)
    assert jats_identity({'doi': DOI, 'pmid': '111'}, ids) == 'matched_identifier'
    assert jats_identity({'doi': DOI, 'pmid': '222', 'title': TITLE}, ids) == 'mismatch'


def test_an_uploaded_workbook_alone_is_a_source():
    result, _session = find('', {}, uploads=[UploadedFile('data.xlsx', make_xlsx({'A': [['x'], [1]]}))])
    assert result.status == m.RESULT_FOUND and result.document.blocks[0].sheet == 'A'


def test_a_mismatched_upload_is_flagged_not_refused():
    data = make_pdf(['Body.'], title='An entirely different synthetic article', doi='')
    result, session = find(f'{TITLE} | Roe', {}, uploads=[UploadedFile('paper.pdf', data)])
    assert result.status == m.RESULT_FOUND and not session.calls
    assert any('does not show the title' in warning for warning in result.document.warnings)


def test_pdf_pages_tables_superscripts_and_references():
    data = make_pdf(['Mean dose was 5 mg.'], html='Rate 1.2 × 10<sup>−3</sup> per day',
                    table=[['Arm', 'n', 'Dose (mg)'], ['A', '24', '1.5'], ['B', '26', '3.0']],
                    references='1. Roe J. An example title about 99 mg. J Example Stud. 2020.')
    blocks, facts = pdftext.pdf_blocks(data)
    table = next(block for block in blocks if block.kind == 'table')
    assert table.page == 1 and table.table_label == 'Table 1'
    assert {(c['row'], c['col']): c['text'] for c in table.cells}[(1, 2)] == '1.5'
    assert any('10⁻³' in block.text for block in blocks)
    assert [block.kind for block in blocks if '99 mg' in block.text] == ['reference']
    assert facts['pages'] == 3
    assert not any('1.5' in block.text for block in blocks if block.kind != 'table')


def test_legends_after_the_reference_list_are_read():
    pdf = make_pdf(['Body.'], references='1. Roe J. An example title. J Example Stud. 2020.')
    import pymupdf
    document = pymupdf.open(stream=pdf, filetype='pdf')
    page = document.new_page()
    page.insert_text((60, 60), 'Figure legends', fontsize=10)
    page.insert_text((60, 90), 'Animals received 7 mg in every arm of the study.', fontsize=10)
    blocks, _facts = pdftext.pdf_blocks(document.tobytes())
    assert [block.kind for block in blocks if '7 mg' in block.text] == ['text']
    assert [block.kind for block in blocks if 'example title' in block.text] == ['reference']


def test_scanned_pages_are_named():
    result, _session = find('', {}, uploads=[UploadedFile('a.pdf', make_pdf(['Body.'], blank_pages=2))])
    assert result.document.main_file().pages_without_text == [3, 4]
    assert 'PDF pages 3, 4 have no text layer' in result.document.warnings


def test_pdf_without_pymupdf_still_has_pages(monkeypatch):
    monkeypatch.setattr(pdftext, '_pymupdf', lambda: None)
    blocks, facts = pdftext.pdf_blocks(make_pdf(['Mean dose was 5 mg.'], references='1. Roe J. Ninety.'))
    assert facts['method'] == 'pypdf' and {block.page for block in blocks} == {1, 2, 3}
    assert any(block.kind == 'reference' for block in blocks)


def test_jats_table_spans_and_superscripts():
    table = ('<table-wrap><label>Table 2</label><caption><p>Doses</p></caption><table><thead><tr><th rowspan="2">Arm</th>'
             '<th colspan="2">Dose</th></tr><tr><th>mg</th><th>n</th></tr></thead><tbody><tr><td>A</td>'
             '<td>1.5 × 10<sup>-3</sup></td><td>24<sup>a</sup></td></tr></tbody></table>'
             '<table-wrap-foot><p>a footnote</p></table-wrap-foot></table-wrap>')
    blocks = jats.jats_blocks(jats.parse_xml(make_jats(table, back='<ref-list><ref><mixed-citation>Roe 99</mixed-citation></ref></ref-list>')))
    block = next(item for item in blocks if item.kind == 'table')
    grid = {(c['row'], c['col']): c for c in block.cells}
    assert grid[(1, 1)]['text'] == 'mg' and grid[(1, 1)]['header']
    assert grid[(2, 1)]['text'] == '1.5 × 10⁻³'
    assert (block.table_label, block.footnotes) == ('Table 2', 'a footnote')
    assert not any('Roe 99' in item.text for item in blocks)


def test_retraction_notices_are_carried():
    routes = pmc_routes(xml=make_jats('<p>x</p>'), is_retracted=True)
    result, _session = find('PMC9990001', routes)
    assert 'retracted' in result.notice
    clean, _session = find('PMC9990001', pmc_routes(xml=make_jats('<p>x</p>')))
    assert clean.notice == 'No notice seen in the sources queried'


# --- workbooks -------------------------------------------------------------

def test_every_sheet_is_read_or_listed():
    data = make_xlsx({'Main': [['Gene', 'Fold'], ['1-Mar', 0.25], ['x', '=1+1']], 'Hidden': [['a'], [2]],
                      'Very': [['b'], [3]]}, hidden={'Hidden': 'hidden', 'Very': 'veryHidden'},
                     formats={('Main', 'B2'): '0%'})
    blocks, record = sheets.xlsx_blocks(data)
    cells = {cell['address']: cell for cell in blocks[0].cells}
    assert cells['B2']['text'] == '25%' and 'stored as 0.25' in cells['B2']['note']
    assert cells['B3']['flag'] == 'formula_without_value'
    assert cells['A2']['flag'] == 'date_like_text'
    assert [(item['sheet'], item['state'], item['read']) for item in record] == [
        ('Main', 'visible', True), ('Hidden', 'hidden', True), ('Very', 'veryHidden', True)]
    assert blocks[1].notes == ['hidden sheet']


def test_csv_records_encoding_and_delimiter():
    blocks, record = sheets.csv_blocks('Größe;n\n1,5;3\n'.encode('cp1252'), name='a.csv')
    assert record[0]['delimiter'] == ';' and 'cp1252' in record[0]['encoding']
    assert blocks[0].cells[0]['text'] == 'Größe'


def test_whole_text_is_returned():
    body = f'<p>{FILLER * 40}</p><p>Last words 77.</p>'
    result, _session = find('', {}, uploads=[UploadedFile('a.xml', make_jats(body))])
    assert result.document.total_chars > 48_000 and not result.document.truncated
    assert 'Last words 77.' in result.document.plain_text()


def damaged_workbook():
    source = zipfile.ZipFile(io.BytesIO(make_xlsx({'A': [['x', 1]]})))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as target:
        for name in source.namelist():
            data = source.read(name)
            target.writestr(name, data[:len(data) // 2] if 'sheet1' in name else data)
    return buffer.getvalue()


@pytest.mark.parametrize('name, data', [
    ('a.csv', b'x,y\n' + b'a' * 200_000 + b',1\n'), ('a.xlsx', damaged_workbook()),
    ('a.xml', make_jats('<sec>' * 3000 + '<p>x</p>' + '</sec>' * 3000))])
def test_a_malformed_file_does_not_end_the_list(tmp_path, name, data):
    from refchecker.retrieval.manifest import find_many
    good = UploadedFile('good.xml', make_jats('<p>Text.</p>'))
    manifest = find_many([('', [UploadedFile(name, data)]), ('', [good])], str(tmp_path))
    assert manifest['papers'][0]['status'] in ('not_found', 'invalid_input') and manifest['papers'][1]['status'] == 'found'
    assert manifest['finished_utc'] and 'unexpected' not in manifest['papers'][0]['message']


def test_old_line_ends_are_read():
    blocks, _record = sheets.csv_blocks(b'arm,n\rA,5\rB,6\r', name='a.csv')
    assert [item['text'] for item in blocks[0].cells] == ['arm', 'n', 'A', '5', 'B', '6']


def test_a_long_supplement_says_which_pages_were_read(monkeypatch):
    monkeypatch.setattr(pdftext, 'MAX_PAGES', 2)
    result = find_full_text('', uploads=[UploadedFile('a.xml', make_jats('<p>Text.</p>')), UploadedFile('s.pdf', make_pdf(blank_pages=3))])
    assert result.document.truncated and 's.pdf: only the first 2 of 5 pages were read' in result.document.warnings


def test_the_cache_keeps_addresses_apart_that_differ_in_any_parameter(tmp_path):
    from refchecker.retrieval.fetch import Fetched
    cache = ResponseCache(str(tmp_path))
    cache.put('https://example.com/d?key=A', Fetched('https://example.com/d', 200, b'AAA'))
    assert cache.get('https://example.com/d?key=B') is None and cache.get('https://example.com/d?key=A').body == b'AAA'
    cache.put('https://api.crossref.org/works?mailto=a%40example.org&rows=5', Fetched('https://api.crossref.org/works', 200, b'{}'))
    assert cache.get('https://api.crossref.org/works?rows=5') is not None


@pytest.mark.parametrize('url', ['http://[64:ff9b::7f00:1]/', 'http://224.0.0.1/', 'http://93.184.216.34:22/'])
def test_embedded_multicast_and_odd_port_addresses_are_refused(url):
    with pytest.raises(FetchError) as caught:
        Fetcher()._check_address(url)
    assert caught.value.status == m.ADDRESS_NOT_ALLOWED


def test_find_many_writes_files_and_a_manifest_without_private_details(tmp_path):
    from refchecker.retrieval.manifest import find_many

    data = make_pdf(['Body.'])
    updates = []

    def finder(spec, **values):
        session = FakeSession({})
        uploads = [UploadedFile('paper.pdf', data)] if spec == 'Local' else []
        return find_full_text('' if uploads else spec, uploads=uploads, fetcher=fetcher(session),
                              **{key: values[key] for key in ('options', 'on_step')})

    manifest = find_many(['Local', DOI], str(tmp_path), finder=finder, progress=updates.append,
                         options=FinderOptions(contact_email='someone@example.org'))
    assert manifest['counts'] == {'found': 1, 'not_found': 1}
    first = manifest['papers'][0]
    assert (tmp_path / first['files'][0]['path']).read_bytes() == data
    assert (tmp_path / first['text_path']).read_text(encoding='utf-8').startswith('[PDF page 1]')
    written = (tmp_path / 'manifest.json').read_text(encoding='utf-8')
    assert 'someone' not in written and str(tmp_path) not in written
    assert (tmp_path / 'manifest.csv').read_text(encoding='utf-8-sig').count('\n') == 3
    assert updates[-1]['completed'] == 2

    stopped = find_many([DOI], str(tmp_path / 'b'), finder=finder, should_stop=lambda: True)
    assert stopped['counts'] == {'cancelled': 1}
