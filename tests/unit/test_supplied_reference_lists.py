"""Reference lists the user supplies in the paper list (one row per citation)."""

import asyncio
import csv
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from refchecker.core import corpus
from refchecker.core.reference_lists import read_reference_lists
from refchecker.core.research_cli import build_research_run, prepare_research_inputs
from tests.unit._resumable_run_scenario import work
from tests.unit.test_research_webui_parity import _download, _request, _run_endpoint_and_wait, stubbed, webui  # noqa: F401
from tests.unit.test_run_resume_and_stop import EXPORT, Folder

DOCS = (Path(__file__).parents[2] / 'docs/RESEARCH.md').read_text(encoding='utf-8')
EXAMPLE = re.search(r'```csv\n(doi,position,citation.*?)```', DOCS, re.DOTALL).group(1)
HEADER = 'doi,position,citation,citation_doi,citation_pmid,source,retrieved,venue\n'
ROW = '10.5555/a.1,1,"Roe J. One. J Example Stud. 2019;4:11.",,,Publisher page,2026-01-31,J Example Med\n'


def _file(folder, text, name='lists.csv'):
    path = folder / name
    path.write_text(text, encoding='utf-8')
    return str(path)


def test_the_example_in_the_documentation(tmp_path):
    first, second = read_reference_lists(_file(tmp_path, EXAMPLE))
    assert (first.spec, second.spec) == ('doi:10.5555/example.1', 'doi:10.5555/example.2')
    assert [reference['raw_text'][:6] for reference in first.references] == ['Roe J,', 'Doe A.']
    assert first.references[1]['doi'] == '10.5555/jes.2020.3' and first.references[1]['doi_source'] == 'supplied'
    assert (first.source, first.retrieved, first.metadata) == ('Publisher page', '2026-01-31', {'venue': 'J Example Med', 'year': '2024'})


def test_rows_are_ordered_by_position_and_grouped_by_article(tmp_path):
    rows = [('10.5555/A.1', 2, 'Second'), ('https://doi.org/10.5555/b.1', 1, 'Other'), ('10.5555/a.1', 1, 'First')]
    text = 'doi\tposition\tcitation\tsource\tretrieved\n' + ''.join(f'{doi}\t{n}\t{name}\tx\t2026-01-31\n' for doi, n, name in rows)
    lists = read_reference_lists(_file(tmp_path, text, 'lists.tsv'))
    assert [(entry.spec, [ref['raw_text'] for ref in entry.references]) for entry in lists] == [
        ('doi:10.5555/a.1', ['First', 'Second']), ('doi:10.5555/b.1', ['Other'])]


@pytest.mark.parametrize('text, messages', [
    ('doi,citation\n10.5555/a.1,x\n', ['line 1, header: missing column(s): source, retrieved.']),
    ('title,citation,source,retrieved\na,b,c,2026-01-31\n', ['line 1, header: no column names the citing article']),
    (HEADER + ROW.replace('"', ''), []),
    (HEADER + ROW.replace('Roe J. One.', 'Roe J, Doe A. One.').replace('"', ''), ['line 2, row: 9 fields, but the header has 8.']),
    (HEADER + ROW.replace('10.5555/a.1', 'my paper'), ['line 2, doi: "my paper" is not a DOI']),
    (HEADER + ROW.replace('10.5555/a.1', ''), ['line 2, doi: empty']),
    (HEADER + ROW.replace('2026-01-31', '31.1.2026'), ['line 2, retrieved: "31.1.2026" is not a date like 2026-01-31']),
    (HEADER + ROW.replace('2026-01-31', '2026-02-30'), ['line 2, retrieved: "2026-02-30" is not a date']),
    (HEADER + ROW.replace('2026-01-31', '2999-01-01'), ['line 2, retrieved: 2999-01-01 is in the future']),
    (HEADER + ROW.replace('Publisher page', ''), ['line 2, source: empty']),
    (HEADER + ROW.replace('",,,', '",doi 12,x1,'), ['line 2, citation_doi: "doi 12" is not a DOI', 'line 2, citation_pmid: "x1" is not a PMID']),
    (HEADER + re.sub('".*"', '', ROW), ['line 2, citation: empty, and neither citation_doi nor citation_pmid is given']),
    (HEADER + ROW + ROW, ['line 3, position: 1 is on line 2 already']),
    (HEADER + ROW + ROW.replace(',1,"', ',3,"'), ['has no number 2']),
    (HEADER + ROW + ROW.replace(',1,"', ',,"'), ['line 3, position: empty']),
    (HEADER + ROW.replace(',1,"', ',one,"'), ['line 2, position: "one" is not a whole number']),
    (HEADER + ROW + ROW.replace(',1,"', ',2,"').replace('Publisher page', 'Index'), ['line 3, source: "Index" differs from "Publisher page" on line 2']),
    (HEADER + ROW.replace('One.', 'One\nline.') + ROW.replace('2026-01-31', 'x'), ['line 4, retrieved: "x"']),
    (HEADER, ['no citations below the header']),
])
def test_mistakes_are_named_by_line_and_column(tmp_path, text, messages):
    path = _file(tmp_path, text)
    if not messages:
        assert len(read_reference_lists(path)) == 1
        return
    with pytest.raises(ValueError) as caught:
        corpus.load_corpus_entries(path)
    assert str(caught.value).startswith('lists.csv: ')  # no folder: the web UI shows this message too
    for message in messages:
        assert message in str(caught.value)


def test_an_ordinary_paper_list_is_read_as_before(tmp_path):
    path = _file(tmp_path, 'doi,venue\n10.5555/a.1,X\n')
    assert read_reference_lists(path) == [] and corpus.load_corpus_entries(path)[0].metadata == {'venue': 'X'}


def test_a_server_reads_the_uploaded_list_the_same_way(tmp_path):
    """The web UI calls these two functions (backend.research_runs)."""
    args = SimpleNamespace(paper_list=_file(tmp_path, EXAMPLE), research_export=str(tmp_path / 'run'), no_llm=True)
    specs, strata = prepare_research_inputs(args, allow_local=False)
    run = build_research_run(args, specs, strata, {'disabled': True}, embedded=True)
    run.input_specs = specs
    assert strata['doi:10.5555/example.1'] == {'venue': 'J Example Med', 'year': '2024'}
    manifest = run.build_manifest('running')['supplied_reference_lists']
    assert (manifest['articles'], manifest['references'], len(manifest['sha256'])) == (2, 3, 64)
    assert manifest['origins'] == [
        {'source': 'Citation index export', 'retrieved': '2026-02-02', 'articles': 1, 'references': 1},
        {'source': 'Publisher page', 'retrieved': '2026-01-31', 'articles': 1, 'references': 2}]


def _write_lists(folder, papers=2, retrieved='2026-01-31', edited=()):
    with open(folder.path / 'lists.csv', 'w', encoding='utf-8', newline='') as handle:
        table = csv.writer(handle)
        table.writerow(['doi', 'citation', 'source', 'retrieved'])
        for paper in range(papers):
            for number in (0, 1, 2, 3):
                item = work(paper, number)
                text = f"Roe A, Doe B. {item['title']}. J Example Stud. {item['year']};{item['volume']}:{item['page']}."
                if (paper, number) in edited:
                    text = text.replace('Roe A', 'Poe C')
                table.writerow([f'10.5555/paper.{paper}', text, 'Publisher page', retrieved])


def _rows(folder):
    lines = (folder.path / 'out/run.references.jsonl').read_text(encoding='utf-8').splitlines()
    return [json.loads(line) for line in lines]


def test_the_export_and_an_edited_list_on_resume(tmp_path):
    folder = Folder(tmp_path / 'run')
    _write_lists(folder)
    options = (*EXPORT, '--disable-parallel')
    done = folder.run(*options, papers='lists.csv')
    assert done.returncode == 0, done.stderr
    rows = _rows(folder)
    assert [(row['input_spec'], row['ref_index'], row['outcome']) for row in rows[:4]] == [
        ('doi:10.5555/paper.0', number, outcome) for number, outcome in ((1, 'verified'), (2, 'verified'), (3, 'verified'), (4, 'not_found'))]
    assert {(row['extraction_method'], row['list_source'], row['list_retrieved']) for row in rows} == {
        ('supplied_list', 'Publisher page', '2026-01-31')}
    with open(tmp_path / 'run/out/run.papers.csv', encoding='utf-8-sig', newline='') as handle:
        assert [row['list_retrieved'] for row in csv.DictReader(handle)] == ['2026-01-31'] * 2

    before = len(folder.lookups)
    folder.run(*options, papers='lists.csv')
    assert len(folder.lookups) == before  # nothing changed, nothing is asked again

    _write_lists(folder, edited={(1, 0)})
    done = folder.run(*options, papers='lists.csv')
    assert 'reference lists of 1 completed paper(s) changed' in done.stdout
    assert {line.split('\t')[0] for line in folder.lookups[before:]} == {'doi:10.5555/paper.1'}
    rows = _rows(folder)
    assert len(rows) == 8 and rows[4]['ref_authors'][0] != rows[0]['ref_authors'][0]

    _write_lists(folder, edited={(1, 0)}, retrieved='2026-02-01')
    folder.run(*options, papers='lists.csv')
    assert {row['list_retrieved'] for row in _rows(folder)} == {'2026-02-01'}


def test_an_edited_list_is_not_answered_from_a_killed_run(tmp_path):
    folder = Folder(tmp_path / 'run')
    _write_lists(folder, papers=1)
    options = (*EXPORT, '--disable-parallel')
    assert folder.run(*options, papers='lists.csv', kill_after=2).returncode == -9
    _write_lists(folder, papers=1, edited={(0, 1)})
    folder.run(*options, papers='lists.csv')
    assert len(folder.lookups) == 2 + 4


def test_paper_takes_one_list(tmp_path, monkeypatch, capsys):
    import sys
    from refchecker.core import refchecker
    monkeypatch.setattr(sys, 'argv', ['academic-refchecker', '--paper', _file(tmp_path, EXAMPLE), '--no-llm'])
    assert refchecker.main() == 1
    assert 'holds the lists of 2 papers. Use --paper-list' in capsys.readouterr().err
    monkeypatch.setattr(sys, 'argv', ['academic-refchecker', '--paper', _file(tmp_path, HEADER + ROW.replace('2026-', '')), '--no-llm'])
    assert refchecker.main() == 1
    assert 'line 2, retrieved' in capsys.readouterr().err


def test_the_web_upload_gives_the_same_export(stubbed, webui, tmp_path):  # noqa: F811
    backend_main = webui[0]
    assert stubbed['run_cli']('--paper-list', _file(tmp_path, EXAMPLE), '--no-llm', '--research-export', str(tmp_path / 'cli')) == 0
    _started, final = _run_endpoint_and_wait(
        backend_main, 'POST', '/api/research/runs',
        files={'paper_list': ('lists.csv', EXAMPLE.encode(), 'text/csv')}, data={'no_llm': 'true'})
    assert final['status'] == 'completed'

    def rows(text):
        kept = ('input_spec', 'ref_index', 'raw_text', 'ref_title', 'ref_doi', 'outcome', 'extraction_method', 'list_source', 'list_retrieved')
        return sorted([str(row[name]) for name in kept] for row in map(json.loads, text.splitlines()))

    web = rows(_download(backend_main, final['run_id'], 'references.jsonl').decode())
    assert len(web) == 3 and web == rows((tmp_path / 'cli.references.jsonl').read_text(encoding='utf-8'))
    manifests = [json.loads(_download(backend_main, final['run_id'], 'manifest.json')), json.loads((tmp_path / 'cli.manifest.json').read_text())]
    assert manifests[0]['supplied_reference_lists'] == manifests[1]['supplied_reference_lists']

    refused = asyncio.run(_request(
        backend_main.app, 'POST', '/api/research/runs', data={'no_llm': 'true'},
        files={'paper_list': ('lists.csv', EXAMPLE.replace('2026-02-02', 'soon').encode(), 'text/csv')}))
    assert refused.status_code == 400 and 'line 4, retrieved: "soon" is not a date' in refused.json()['detail']
