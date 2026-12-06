"""CLI / bulk reference-manager export (``--report-format ris``).

The shared-core counterpart of the WebUI's RIS export and "Send to Zotero"
button: only verifier-corrected metadata reaches the reference manager.
"""
from refchecker.core.report_builder import ReportBuilder
from refchecker.utils.ris_export import is_exportable_record, record_to_ris, records_to_ris


def _record(**overrides):
    record = {
        'source_paper_id': 'paper-1',
        'source_title': 'Source Paper',
        'ref_title': 'Atention is all you need',
        'ref_authors_cited': 'A. Vaswani, N. Shazeer, et al.',
        'ref_year_cited': 2016,
        'ref_url_cited': 'https://example.org/cited',
        'error_type': 'multiple',
        'error_details': '- Title mismatch\n- Year mismatch',
        'ref_title_correct': 'Attention is all you need',
        'ref_authors_correct': 'Ashish Vaswani, Noam Shazeer',
        'ref_year_correct': 2017,
        'ref_venue_correct': 'Advances in Neural Information Processing Systems',
        'ref_verified_url': 'https://www.semanticscholar.org/paper/abc',
        'original_reference': {
            'title': 'Atention is all you need',
            'authors': ['A. Vaswani', 'N. Shazeer', 'et al.'],
            'year': 2016,
            'venue': 'NIPS',
            'doi': 'https://doi.org/10.5555/3295222.3295349',
        },
    }
    record.update(overrides)
    return record


def test_record_uses_corrected_metadata_never_the_flagged_cited_values():
    ris = record_to_ris(_record())
    lines = ris.split('\n')
    assert lines[0] == 'TY  - JOUR'
    assert 'TI  - Attention is all you need' in lines
    assert 'AU  - Ashish Vaswani' in lines
    assert 'AU  - Noam Shazeer' in lines
    assert 'PY  - 2017' in lines
    assert 'JO  - Advances in Neural Information Processing Systems' in lines
    assert 'DO  - 10.5555/3295222.3295349' in lines
    assert 'UR  - https://doi.org/10.5555/3295222.3295349' in lines
    assert lines[-1] == 'ER  - '
    # None of the wrong as-cited values leak into the library entry.
    assert 'Atention' not in ris
    assert '2016' not in ris
    assert 'NIPS' not in ris
    assert 'et al' not in ris


def test_uncorrected_fields_fall_back_to_the_cited_reference():
    record = _record()
    for field in ('ref_title_correct', 'ref_authors_correct', 'ref_venue_correct'):
        del record[field]
    record['ref_title'] = 'Attention is all you need'
    ris = record_to_ris(record)
    assert 'TI  - Attention is all you need' in ris
    assert 'AU  - A. Vaswani' in ris
    assert 'AU  - N. Shazeer' in ris
    assert 'AU  - et al.' not in ris
    assert 'JO  - NIPS' in ris
    assert 'PY  - 2017' in ris


def test_arxiv_reference_is_a_generic_entry_with_accession_and_abs_url():
    record = _record(
        ref_arxiv_correct='1706.03762',
        ref_venue_correct='arXiv',
        original_reference={'authors': ['A. Vaswani'], 'venue': 'arXiv'},
    )
    lines = record_to_ris(record).split('\n')
    assert lines[0] == 'TY  - GEN'
    assert 'T2  - arXiv' in lines
    assert 'AN  - arXiv:1706.03762' in lines
    assert 'UR  - https://arxiv.org/abs/1706.03762' in lines


def test_conference_venue_maps_to_cpaper():
    record = _record(ref_venue_correct='Proceedings of the 31st Conference on NeurIPS')
    lines = record_to_ris(record).split('\n')
    assert lines[0] == 'TY  - CPAPER'
    assert 'T2  - Proceedings of the 31st Conference on NeurIPS' in lines


def test_values_are_flattened_to_one_line():
    ris = record_to_ris(_record(ref_title_correct='Attention is\n all  you need'))
    assert 'TI  - Attention is all you need' in ris.split('\n')


def test_unverified_and_likely_hallucinated_records_are_not_exported():
    unverified = {
        'ref_title': 'A paper nobody can find',
        'ref_authors_cited': 'Nobody',
        'ref_url_cited': 'https://example.org/x',
        'error_type': 'unverified',
        'error_details': 'Paper not found by any checker',
    }
    hallucinated = _record(hallucination_assessment={'verdict': 'LIKELY'})
    no_match = {'ref_title': 'Flagged, but never matched', 'error_type': 'url'}
    assert not is_exportable_record(unverified)
    assert not is_exportable_record(hallucinated)
    assert not is_exportable_record(no_match)
    assert record_to_ris(unverified) is None
    assert records_to_ris([unverified, hallucinated, no_match]) == ''


def test_records_to_ris_numbers_only_the_exported_entries():
    skipped = {'ref_title': 'Unknown', 'error_type': 'unverified'}
    out = records_to_ris([_record(), skipped, _record(ref_title_correct='Second paper')])
    assert out.count('TY  - ') == 2
    assert 'ID  - ref-1' in out and 'ID  - ref-2' in out and 'ID  - ref-3' not in out
    assert out.endswith('ER  - \n')
    assert '\n\nTY  - ' in out


def test_report_builder_writes_ris_report(tmp_path):
    """--report-format ris goes through the same ReportBuilder the CLI and the
    bulk runner both use."""
    report_file = tmp_path / 'report.ris'
    builder = ReportBuilder(report_file=str(report_file), report_format='ris')
    payload = builder.build_structured_report_payload(
        [_record(), {'ref_title': 'Unknown', 'ref_authors_cited': 'X', 'error_type': 'unverified',
                     'error_details': 'Paper not found by any checker'}],
        {'total_papers_processed': 1, 'total_references_processed': 2},
    )
    builder.write_structured_report(payload)

    text = report_file.read_text(encoding='utf-8')
    assert text.count('TY  - ') == 1
    assert 'TI  - Attention is all you need' in text
    assert 'Unknown' not in text


def test_cli_accepts_ris_report_format(monkeypatch):
    """The flag is exposed by the shared CLI parser (used by run_refchecker.py
    and the bulk entry points)."""
    import argparse

    from refchecker.core import refchecker as core

    captured = {}
    original_parse = argparse.ArgumentParser.parse_args

    def _capture(self, *args, **kwargs):
        namespace = original_parse(self, ['--paper', 'x', '--report-format', 'ris'])
        captured['format'] = namespace.report_format
        raise SystemExit(0)

    monkeypatch.setattr(argparse.ArgumentParser, 'parse_args', _capture)
    try:
        core.main()
    except SystemExit:
        pass
    assert captured['format'] == 'ris'
