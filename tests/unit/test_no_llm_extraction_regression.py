"""Regression tests for bibliography extraction without an LLM.

``python run_refchecker.py --paper 1706.03762`` (no LLM configured) used to
print "Biblatex parser returned no valid references", extract zero references
and exit 0.  Three independent causes are pinned down here with a fixture in
the paper's bibliography format:

1. the bibliography is an inline ``thebibliography`` in the .tex source (no
   .bbl file), which the arXiv source reader ignored;
2. the PDF fallback text ("[1] Authors. Title. Venue, year.") was routed to a
   parser that left most titles empty, so every reference was discarded;
3. an empty result was reported as success (exit code 0, no report record).

All three execution paths (CLI, bulk, WebUI) share the code under test.
No network access.
"""

import csv
import gzip
import inspect
import io
import json
import runpy
import tarfile

import pytest

from refchecker.core import bulk_pipeline
from refchecker.core.bulk_pipeline import (
    AsyncHallucinationPool,
    BulkLLMExtractionBatcher,
    BulkPaperJob,
    BulkVerificationCache,
    _apply_bulk_results,
    _process_bulk_paper_job,
    parse_references_bulk,
)
from refchecker.core.refchecker import ArxivReferenceChecker
from refchecker.core.report_builder import ReportBuilder
from refchecker.utils import arxiv_utils
from refchecker.utils.extraction_status import (
    EXIT_CODE_EXTRACTION_FAILED,
    EXTRACTION_FAILED_STATUS,
    build_extraction_failure_entry,
    build_extraction_status,
    extraction_failure_exit_code,
    is_extraction_failure_record,
)
from refchecker.utils.text_utils import extract_latex_references


# --------------------------------------------------------------------------
# fixture: the bibliography format of arXiv 1706.03762 ("Attention Is All You Need")
# --------------------------------------------------------------------------

# ms.tex of 1706.03762 carries the compiled bibliography inline (plain style:
# \bibitem{key}, \newblock, {\em venue}); there is no .bbl file in the source.
ATTENTION_MS_TEX = r"""\documentclass{article}
\begin{document}
\title{Attention Is All You Need}
\maketitle
Recurrent models \citep{hochreiter1997} and attention \citep{bahdanau2014neural,layernorm2016}.
% \bibliography{refs}
%\begin{thebibliography}{1}
%\bibitem{old} A commented-out entry that must be ignored.
%\end{thebibliography}

\begin{thebibliography}{10}

\bibitem{layernorm2016}
Jimmy~Lei Ba, Jamie~Ryan Kiros, and Geoffrey~E Hinton.
\newblock Layer normalization.
\newblock {\em arXiv preprint arXiv:1607.06450}, 2016.

\bibitem{bahdanau2014neural}
Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio.
\newblock Neural machine translation by jointly learning to align and
  translate.
\newblock {\em CoRR}, abs/1409.0473, 2014.

\bibitem{hochreiter1997}
Sepp Hochreiter and J{\"u}rgen Schmidhuber.
\newblock Long short-term memory.
\newblock {\em Neural computation}, 9(8):1735--1780, 1997.

\bibitem{neural_gpu}
{\L}ukasz Kaiser and Ilya Sutskever.
\newblock Neural {GPU}s learn algorithms.
\newblock In {\em International Conference on Learning Representations
  (ICLR)}, 2016.

\end{thebibliography}
\end{document}
"""

# The same references as pypdf prints them from the PDF (numbered plain style).
ATTENTION_PDF_REFERENCES = """References
[1] Jimmy Lei Ba, Jamie Ryan Kiros, and Geoffrey E Hinton. Layer normalization. arXiv preprint
arXiv:1607.06450, 2016.
[2] Dzmitry Bahdanau, Kyunghyun Cho, and Yoshua Bengio. Neural machine translation by jointly
learning to align and translate. CoRR, abs/1409.0473, 2014.
[3] Sepp Hochreiter and J\u00fcrgen Schmidhuber. Long short-term memory. Neural computation,
9(8):1735\u20131780, 1997.
[4] \u0141ukasz Kaiser and Ilya Sutskever. Neural GPUs learn algorithms. In International Conference
on Learning Representations (ICLR), 2016.
"""

EXPECTED_TITLES = [
    'Layer normalization',
    'Neural machine translation by jointly learning to align and translate',
    'Long short-term memory',
    'Neural GPUs learn algorithms',
]


def _no_llm_checker(**kwargs):
    checker = ArxivReferenceChecker(**kwargs)
    checker.llm_extractor = None
    return checker


# --------------------------------------------------------------------------
# cause 1: inline thebibliography in the arXiv source
# --------------------------------------------------------------------------

def test_inline_thebibliography_is_found_in_tex_source():
    bibliography = arxiv_utils.extract_inline_thebibliography({'ms.tex': ATTENTION_MS_TEX}, 'ms.tex')
    assert bibliography is not None
    assert bibliography.count('\\bibitem') == 4
    assert 'commented-out' not in bibliography


def test_1706_03762_inline_bibliography_is_parsed_without_llm():
    bibliography = arxiv_utils.extract_inline_thebibliography({'ms.tex': ATTENTION_MS_TEX}, 'ms.tex')
    refs = extract_latex_references(bibliography, None)
    assert [r['title'] for r in refs] == EXPECTED_TITLES
    assert refs[0]['authors'] == ['Jimmy Lei Ba', 'Jamie Ryan Kiros', 'Geoffrey E Hinton']
    assert refs[1]['authors'] == ['Dzmitry Bahdanau', 'Kyunghyun Cho', 'Yoshua Bengio']
    assert [r['year'] for r in refs] == [2016, 2014, 1997, 2016]
    assert refs[3]['authors'][1] == 'Ilya Sutskever'
    assert refs[3]['authors'][0].endswith('ukasz Kaiser') and refs[3]['authors'][0][0] in 'L\u0141'


def test_get_bibtex_content_returns_inline_bibliography(monkeypatch, tmp_path):
    archive_path = tmp_path / 'source.tar.gz'
    with tarfile.open(archive_path, 'w:gz') as tar:
        data = ATTENTION_MS_TEX.encode('utf-8')
        info = tarfile.TarInfo('ms.tex')
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    files = arxiv_utils._read_arxiv_source_archive(str(archive_path))
    assert list(files) == ['ms.tex']

    inline = arxiv_utils.extract_inline_thebibliography(files, 'ms.tex')
    monkeypatch.setattr(arxiv_utils, 'extract_arxiv_id_from_paper', lambda paper: '1706.03762')
    monkeypatch.setattr(arxiv_utils, 'download_arxiv_source', lambda arxiv_id: (ATTENTION_MS_TEX, None, inline))
    content = arxiv_utils.get_bibtex_content(object())
    assert content is not None
    assert len(extract_latex_references(content, None)) == 4


def test_single_file_gzip_submission_is_read(tmp_path):
    payload = tmp_path / 'source'
    payload.write_bytes(gzip.compress(ATTENTION_MS_TEX.encode('utf-8')))
    files = arxiv_utils._read_arxiv_source_archive(str(payload))
    assert len(files) == 1
    assert '\\begin{thebibliography}' in next(iter(files.values()))


def test_duplicate_bbl_files_do_not_double_the_reference_list():
    bbl = (
        '\\begin{thebibliography}{1}\n'
        '\\bibitem{a} A. Author.\n\\newblock First title here.\n\\newblock {\\em Venue}, 2020.\n\n'
        '\\bibitem{b} B. Author.\n\\newblock Second title here.\n\\newblock {\\em Venue}, 2021.\n'
        '\\end{thebibliography}\n'
    )
    combined = arxiv_utils.select_bbl_content({'main.bbl': bbl, 'backup/copy.bbl': bbl}, 'main.tex')
    assert combined.count('\\bibitem{a}') == 1
    assert len(extract_latex_references(combined, None)) == 2


def test_source_bib_is_opt_in_and_restricted_to_cited_keys(monkeypatch):
    bib = (
        '@article{cited, title={A Cited Paper}, author={Doe, Jane}, year={2020}}\n'
        '@article{uncited, title={An Uncited Paper}, author={Roe, Rick}, year={2021}}\n'
    )
    tex = 'Some text \\cite{cited}.'
    monkeypatch.setattr(arxiv_utils, 'extract_arxiv_id_from_paper', lambda paper: '2401.00001')
    monkeypatch.setattr(arxiv_utils, 'download_arxiv_source', lambda arxiv_id: (tex, bib, None))
    monkeypatch.setattr(arxiv_utils, '_SOURCE_TEX_CACHE', {})

    monkeypatch.delenv('REFCHECKER_USE_SOURCE_BIB', raising=False)
    assert arxiv_utils.get_bibtex_content(object()) is None  # .bbl-only policy by default

    monkeypatch.setenv('REFCHECKER_USE_SOURCE_BIB', '1')
    content = arxiv_utils.get_bibtex_content(object())
    assert content is not None
    assert 'A Cited Paper' in content
    assert 'An Uncited Paper' not in content


# --------------------------------------------------------------------------
# cause 2: numbered PDF reference text
# --------------------------------------------------------------------------

def test_1706_03762_pdf_reference_text_is_parsed_without_llm():
    checker = _no_llm_checker()
    refs = checker.parse_references(ATTENTION_PDF_REFERENCES)
    assert [r['title'] for r in refs] == EXPECTED_TITLES
    assert refs[2]['authors'] == ['Sepp Hochreiter', 'J\u00fcrgen Schmidhuber']
    assert [r['year'] for r in refs] == [2016, 2014, 1997, 2016]
    assert refs[0]['arxiv_id'] == '1607.06450'
    # heuristic output is usable but flagged as lower confidence
    assert checker.fatal_error is False
    assert checker.used_unreliable_extraction is True
    assert all(r['extraction_confidence'] == 'low' for r in refs)


def test_unparseable_text_yields_no_references_instead_of_garbage():
    checker = _no_llm_checker()
    assert checker.parse_references('Just a paragraph of prose.\nNo reference list here.\n') == []


def test_bulk_path_parses_the_same_text_without_llm():
    cli_checker = _no_llm_checker()
    bulk_checker = _no_llm_checker()
    batcher = BulkLLMExtractionBatcher(enabled=False)
    try:
        bulk_refs = parse_references_bulk(bulk_checker, ATTENTION_PDF_REFERENCES, batcher)
        bulk_bbl_refs = parse_references_bulk(
            bulk_checker,
            arxiv_utils.extract_inline_thebibliography({'ms.tex': ATTENTION_MS_TEX}, 'ms.tex'),
            batcher,
        )
    finally:
        batcher.close()
    cli_refs = cli_checker.parse_references(ATTENTION_PDF_REFERENCES)
    assert [r['title'] for r in bulk_refs] == [r['title'] for r in cli_refs] == EXPECTED_TITLES
    assert [r['authors'] for r in bulk_refs] == [r['authors'] for r in cli_refs]
    assert [r['title'] for r in bulk_bbl_refs] == EXPECTED_TITLES
    assert bulk_checker.fatal_error is False


def test_webui_wrapper_uses_shared_detection_and_status():
    wrapper = pytest.importorskip('backend.refchecker_wrapper')
    source = inspect.getsource(wrapper)
    assert wrapper.is_compiled_latex_bibliography is not None
    assert 'is_compiled_latex_bibliography(bibtex_content)' in source
    assert 'build_extraction_status(' in source
    # the old wrapper-local detection must not come back
    assert "'\\\\begin{thebibliography}' in bibtex_content" not in source


# --------------------------------------------------------------------------
# cause 3: an empty result must be an explicit failure
# --------------------------------------------------------------------------

def test_extraction_status_block():
    assert build_extraction_status(3) == {'extraction_status': 'ok', 'extraction_failure_reason': None}
    failed = build_extraction_status(0, extraction_method='pdf', llm_available=False)
    assert failed['extraction_status'] == EXTRACTION_FAILED_STATUS == 'extraction_failed'
    assert 'No references could be extracted' in failed['extraction_failure_reason']
    assert 'LLM' in failed['extraction_failure_reason']


def test_exit_code_policy():
    assert EXIT_CODE_EXTRACTION_FAILED not in (0, 1)
    assert extraction_failure_exit_code(failed_papers=0, total_papers=1) == 0
    assert extraction_failure_exit_code(failed_papers=1, total_papers=1) == EXIT_CODE_EXTRACTION_FAILED
    # bulk: partial failures are recorded per paper, the run itself succeeded
    assert extraction_failure_exit_code(failed_papers=1, total_papers=3) == 0
    assert extraction_failure_exit_code(failed_papers=3, total_papers=3) == EXIT_CODE_EXTRACTION_FAILED


@pytest.mark.parametrize('report_format', ['json', 'jsonl', 'csv', 'text'])
def test_report_records_extraction_failure(tmp_path, report_format):
    entry = build_extraction_failure_entry(
        source_paper_id='1706.03762',
        source_title='Attention Is All You Need',
        source_url='https://arxiv.org/abs/1706.03762',
        reason='Could not locate a bibliography section',
    )
    assert is_extraction_failure_record(entry)
    report_file = tmp_path / f'report.{report_format}'
    builder = ReportBuilder(report_file=str(report_file), report_format=report_format)
    payload = builder.build_structured_report_payload([entry], {'total_papers_processed': 1})
    assert payload['summary']['papers_extraction_failed'] == 1
    assert payload['summary']['flagged_records'] == 0
    assert payload['papers'][0]['extraction_status'] == 'extraction_failed'
    builder.write_structured_report(payload)
    text = report_file.read_text(encoding='utf-8')

    if report_format == 'json':
        data = json.loads(text)
        assert data['summary']['papers_extraction_failed'] == 1
        record = data['records'][0]
    elif report_format == 'jsonl':
        record = json.loads(text.splitlines()[0])
    elif report_format == 'csv':
        record = next(csv.DictReader(io.StringIO(text)))
    else:
        assert 'REFERENCE EXTRACTION FAILED: Attention Is All You Need' in text
        assert 'extraction_failed' in text
        return
    assert record['source_paper_id'] == '1706.03762'
    assert record['error_type'] == 'extraction_failed'
    assert 'Could not locate a bibliography section' in record['error_details']
    assert not record['ref_title']


def test_cli_run_records_failure_and_keeps_report(tmp_path):
    paper = tmp_path / 'notes.txt'
    paper.write_text('Just a paragraph of prose.\nNo reference list here.\n', encoding='utf-8')
    report_file = tmp_path / 'report.json'
    checker = _no_llm_checker(report_file=str(report_file), report_format='json')

    checker.run(local_pdf_path=str(paper))

    assert len(checker.extraction_failures) == 1
    assert extraction_failure_exit_code(len(checker.extraction_failures), 1) == EXIT_CODE_EXTRACTION_FAILED
    data = json.loads(report_file.read_text(encoding='utf-8'))
    assert data['summary']['total_references_processed'] == 0
    assert data['summary']['papers_extraction_failed'] == 1
    record = data['records'][0]
    assert record['record_type'] == 'paper_status'
    assert record['paper_status'] == 'extraction_failed'
    assert record['error_type'] == 'extraction_failed'


def test_bulk_job_records_failure_per_paper_and_continues(tmp_path):
    paper = tmp_path / 'notes.txt'
    paper.write_text('Just a paragraph of prose.\nNo reference list here.\n', encoding='utf-8')
    worker = _no_llm_checker()
    batcher = BulkLLMExtractionBatcher(enabled=False)
    pool = AsyncHallucinationPool(max_workers=1)
    try:
        result, pending = _process_bulk_paper_job(
            checker=worker,
            job=BulkPaperJob(index=0, input_spec=str(paper)),
            debug_mode=False,
            extraction_batcher=batcher,
            hallucination_pool=pool,
            verification_cache=BulkVerificationCache(),
        )
    finally:
        batcher.close()
        pool.shutdown(wait=True)

    assert pending == []
    assert result.references_processed == 0
    assert len(result.errors) == 1
    assert is_extraction_failure_record(result.errors[0])
    assert result.errors[0]['error_type'] == 'extraction_failed'

    # aggregated into the root checker: the failure is report data, not a fatal run error
    root = _no_llm_checker()
    ok_result = bulk_pipeline.BulkPaperResult(
        index=1, input_spec='other', paper_id='other', title='Other', source_url='other',
        elapsed_seconds=0.0, references_processed=5, total_errors_found=0, total_warnings_found=0,
        total_info_found=0, total_unverified_refs=0, total_arxiv_refs=0, total_non_arxiv_refs=5,
        total_other_refs=0, papers_with_errors=0, papers_with_warnings=0, papers_with_info=0,
    )
    _apply_bulk_results(root, [result, ok_result])
    assert root.fatal_error is False
    assert root.total_papers_processed == 2
    assert root.total_references_processed == 5
    assert len(root.extraction_failures) == 1
    payload = root._build_structured_report_payload()
    assert payload['summary']['papers_extraction_failed'] == 1
    assert extraction_failure_exit_code(len(root.extraction_failures), root.total_papers_processed) == 0


@pytest.mark.parametrize('entry_point', ['module', 'script'])
def test_entry_points_propagate_main_return_code(monkeypatch, entry_point):
    import refchecker.core.refchecker as core

    monkeypatch.setattr(core, 'main', lambda: EXIT_CODE_EXTRACTION_FAILED)
    with pytest.raises(SystemExit) as excinfo:
        if entry_point == 'module':
            runpy.run_module('refchecker', run_name='__main__')
        else:
            import os
            script = os.path.join(os.path.dirname(__file__), '..', '..', 'run_refchecker.py')
            runpy.run_path(script, run_name='__main__')
    assert excinfo.value.code == EXIT_CODE_EXTRACTION_FAILED
