#!/usr/bin/env python3
"""Build ``src/refchecker/data/nlm_journals.tsv.gz`` from NLM's journal list.

Source: https://ftp.ncbi.nlm.nih.gov/pubmed/J_Medline.txt (US National
Library of Medicine, public domain). One line per journal:
``JournalTitle<TAB>MedAbbr<TAB>IsoAbbr`` (IsoAbbr left empty when it equals
MedAbbr), after a ``#`` header naming the source and its date. The file is
written byte-for-byte reproducibly (gzip mtime 0) so a rebuild from the same
list gives the same file.

    python scripts/build_nlm_journals.py J_Medline.txt
    python scripts/build_nlm_journals.py --download
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import os
import sys
import urllib.request

SOURCE_URL = 'https://ftp.ncbi.nlm.nih.gov/pubmed/J_Medline.txt'
OUTPUT = os.path.join(os.path.dirname(__file__), '..', 'src', 'refchecker', 'data', 'nlm_journals.tsv.gz')


def parse(text: str):
    record = {}
    for line in text.splitlines():
        if line.startswith('-----'):
            if record:
                yield record
            record = {}
            continue
        key, _, value = line.partition(': ')
        record[key.strip()] = value.strip()
    if record:
        yield record


def build(text: str, source_date: str) -> bytes:
    rows = []
    for record in parse(text):
        title = record.get('JournalTitle', '').replace('\t', ' ')
        if not title:
            continue
        med = record.get('MedAbbr', '').replace('\t', ' ')
        iso = record.get('IsoAbbr', '').replace('\t', ' ')
        rows.append('\t'.join((title, med, '' if iso == med else iso)))
    header = f'# NLM J_Medline.txt ({SOURCE_URL}), retrieved {source_date}, {len(rows)} journals\n'
    return gzip.compress((header + '\n'.join(rows) + '\n').encode('utf-8'), 9, mtime=0)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('source', nargs='?', help='a downloaded J_Medline.txt')
    parser.add_argument('--download', action='store_true', help=f'fetch {SOURCE_URL}')
    parser.add_argument('--date', help='retrieval date to record (default: today, UTC)')
    args = parser.parse_args(argv)
    if args.download:
        with urllib.request.urlopen(SOURCE_URL, timeout=120) as response:  # noqa: S310 (fixed https URL)
            text = response.read().decode('utf-8')
    elif args.source:
        with open(args.source, encoding='utf-8') as handle:
            text = handle.read()
    else:
        parser.error('give a J_Medline.txt path or --download')
    date = args.date or datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d')
    data = build(text, date)
    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    with open(OUTPUT, 'wb') as handle:
        handle.write(data)
    print(f'Wrote {os.path.normpath(OUTPUT)} ({len(data)} bytes)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
