#!/usr/bin/env python3
"""Evaluate deterministic (no-LLM, no-GROBID) bibliography extraction on real arXiv papers.

The corpus spans the bibliography styles the shared extraction core has to cope
with: BibTeX-generated ``.bbl`` files (plain / natbib / ACL / IEEE / ACM / REVTeX),
biblatex ``.bbl`` datalists, inline ``thebibliography`` blocks, ``.bib``-only
sources and PDF-only papers (numbered and author-year reference lists).

For each case the script runs ``ArxivReferenceChecker.extract_bibliography`` -
the same entry point the CLI, bulk and WebUI paths use - with no LLM configured,
and compares the result with ground truth derived from the paper's own source:

* ``n_true``    - number of ``\\bibitem`` / biblatex ``\\entry`` items (or a
                  hand count for PDF-only papers)
* ``title_acc`` - share of true titles (from the paper's ``.bib`` when it ships
                  one, otherwise from the source-mode extraction) that appear
                  among the extracted titles (normalised similarity >= 0.9)
* fill rates    - share of extracted references with title / authors / year / venue

Downloads are cached (``--cache-dir``) so reruns are offline and reproducible.

Usage:
    python scripts/eval_deterministic_extraction.py --cache-dir /tmp/refchecker-eval \
        --save after.json [--compare before.json] [--only 1706.03762] [--dump-dir out/]
"""

import argparse
import difflib
import gzip
import io
import json
import logging
import os
import re
import sys
import tarfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, 'src'))

USER_AGENT = {'User-Agent': 'refchecker-eval/0.1'}

# (arxiv_id, mode, style label, hand-counted truth or None)
#   mode 'auto' - whatever the shared core picks (source first, then PDF)
#   mode 'bib'  - hide the .bbl so only .tex + .bib are available
#   mode 'pdf'  - hide the LaTeX source entirely (PDF text only)
CORPUS = [
    ('1706.03762', 'auto', 'inline thebibliography (plain)', None),
    ('1301.3781', 'auto', 'inline thebibliography (hand-written)', None),
    ('1801.00862', 'auto', 'inline thebibliography (physics)', None),
    ('1903.08560', 'auto', 'inline thebibliography (plainnat)', None),
    ('1503.02531', 'auto', '.bbl plain', None),
    ('1512.03385', 'auto', '.bbl ieee (CVPR)', None),
    ('2304.02643', 'auto', '.bbl ieee_fullname', None),
    ('1506.01497', 'auto', '.bbl IEEEtran', None),
    ('2404.19756', 'auto', '.bbl unsrt', None),
    ('2005.14165', 'auto', '.bbl alpha', None),
    ('1810.04805', 'auto', '.bbl acl_natbib', None),
    ('2010.11929', 'auto', '.bbl iclr natbib', None),
    ('2006.11239', 'auto', '.bbl plainnat (neurips)', None),
    ('2103.00020', 'auto', '.bbl icml natbib', None),
    ('2402.03300', 'auto', '.bbl abbrvnat', None),
    ('2203.02155', 'auto', '.bbl apalike', None),
    ('1701.02434', 'auto', '.bbl imsart-nameyear', None),
    ('2004.12832', 'auto', '.bbl ACM-Reference-Format', None),
    ('1803.08823', 'auto', '.bbl REVTeX apsrev4-1', None),
    ('2106.10165', 'auto', '.bbl utphys', None),
    ('1207.0580', 'auto', '.bbl Science (no titles)', None),
    ('2312.00752', 'auto', 'biblatex .bbl', None),
    ('1906.02691', 'auto', 'biblatex .bbl', None),
    ('2006.11239', 'bib', '.bib only (bbl hidden)', None),
    ('2302.13971', 'bib', '.bib only (bbl hidden)', None),
    ('1412.6980', 'auto', 'PDF only, author-year', 23),
    ('1707.06347', 'auto', 'PDF only, alpha labels', 14),
    ('1706.03762', 'pdf', 'PDF numbered [n] (plain)', None),
    ('1512.03385', 'pdf', 'PDF numbered [n] (ieee)', None),
    ('1506.01497', 'pdf', 'PDF numbered [n] (IEEEtran)', None),
    ('2006.11239', 'pdf', 'PDF numbered [n] (plainnat)', None),
    ('2004.12832', 'pdf', 'PDF numbered [n] (ACM)', None),
    ('1810.04805', 'pdf', 'PDF author-year (ACL)', None),
    ('2010.11929', 'pdf', 'PDF author-year (ICLR)', None),
    ('2103.00020', 'pdf', 'PDF author-year (ICML)', None),
]


# --------------------------------------------------------------------------
# download cache
# --------------------------------------------------------------------------

def cached_fetch(cache_dir, arxiv_id, kind):
    import requests
    path = os.path.join(cache_dir, f"{arxiv_id.replace('/', '_')}.{kind}")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        with open(path, 'rb') as handle:
            return handle.read()
    url = f'https://arxiv.org/e-print/{arxiv_id}' if kind == 'src' else f'https://arxiv.org/pdf/{arxiv_id}'
    response = _REAL_GET(url, headers=USER_AGENT, timeout=120)
    response.raise_for_status()
    with open(path, 'wb') as handle:
        handle.write(response.content)
    time.sleep(2)  # be gentle with arxiv.org
    return response.content


def read_source_files(data):
    """Return {name: text} for .tex/.bbl/.bib members of an arXiv e-print payload."""
    files = {}
    if data[:4] == b'%PDF':
        return files
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as tar:
            for member in tar.getmembers():
                if member.isfile() and member.name.lower().endswith(('.tex', '.bbl', '.bib')):
                    files[member.name] = tar.extractfile(member).read().decode('utf-8', 'replace')
    except tarfile.ReadError:
        try:
            files['main.tex'] = gzip.decompress(data).decode('utf-8', 'replace')
        except OSError:
            pass
    return files


# --------------------------------------------------------------------------
# ground truth (independent of the code under test)
# --------------------------------------------------------------------------

def _strip_comments(tex):
    return re.sub(r'(?<!\\)%.*', '', tex)


def true_reference_count(files):
    best = 0
    for name, content in files.items():
        if name.endswith('.bbl'):
            keys = set(re.findall(r'\\bibitem\s*(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\s*%?\s*\{([^}]+)\}', content, re.S))
            n_bibitem = len(keys) or len(re.findall(r'\\bibitem\b', content))
            n_entry = len(set(re.findall(r'^\s*\\entry\{([^}]+)\}', content, re.M)))
            best = max(best, n_bibitem, n_entry)
    if best:
        return best
    for name, content in files.items():
        if name.endswith('.tex'):
            best = max(best, len(re.findall(r'\\bibitem\b', _strip_comments(content))))
    return best


def _balanced(text, start):
    depth, i = 0, start
    while i < len(text):
        if text[i] == '{':
            depth += 1
        elif text[i] == '}':
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i
        i += 1
    return text[start + 1:], len(text)


def bib_titles(files):
    """Tiny independent .bib reader: {key: title}."""
    titles = {}
    for name, content in files.items():
        if not name.endswith('.bib'):
            continue
        for match in re.finditer(r'@(\w+)\s*\{\s*([^,\s]+)\s*,', content):
            if match.group(1).lower() in ('string', 'comment', 'preamble'):
                continue
            nxt = re.search(r'\n\s*@\w+\s*\{', content[match.end():])
            body = content[match.end(): match.end() + nxt.start()] if nxt else content[match.end():]
            title_match = re.search(r'(?<![a-z])title\s*=\s*', body, re.I)
            if not title_match:
                continue
            pos = title_match.end()
            if pos < len(body) and body[pos] == '{':
                title, _ = _balanced(body, pos)
            elif pos < len(body) and body[pos] == '"':
                end = body.find('"', pos + 1)
                title = body[pos + 1:end]
            else:
                continue
            titles[match.group(2)] = title
    return titles


def norm_title(title):
    title = re.sub(r'\\[a-zA-Z]+\s*', ' ', title or '')
    title = re.sub(r'[^a-z0-9 ]+', ' ', title.lower())
    return re.sub(r'\s+', ' ', title).strip()


def title_recall(true_titles, extracted_titles):
    """Share of true titles found among the extracted titles."""
    true_norm = [norm_title(t) for t in true_titles if norm_title(t)]
    ext_norm = [norm_title(t) for t in extracted_titles if norm_title(t)]
    if not true_norm:
        return None
    ext_set = set(ext_norm)
    hits = 0
    for title in true_norm:
        if title in ext_set:
            hits += 1
            continue
        close = difflib.get_close_matches(title, ext_norm, n=1, cutoff=0.9)
        if close:
            hits += 1
    return hits / len(true_norm)


# --------------------------------------------------------------------------
# running the shared core
# --------------------------------------------------------------------------

class _FakeResponse:
    def __init__(self, content):
        self.content = content
        self.status_code = 200
        self.headers = {}
        self.text = ''

    def raise_for_status(self):
        return None


class _Paper:
    def __init__(self, arxiv_id):
        self.arxiv_id = arxiv_id
        self.title = f'arXiv:{arxiv_id}'
        self.pdf_url = f'https://arxiv.org/pdf/{arxiv_id}'
        self.entry_id = f'https://arxiv.org/abs/{arxiv_id}'
        self.authors = []

    def get_short_id(self):
        return self.arxiv_id


_REAL_GET = None


def emit(*args):
    print(*args, file=sys.__stdout__, flush=True)


def run_case(cache_dir, arxiv_id, mode):
    import requests
    from refchecker.core.refchecker import ArxivReferenceChecker
    from refchecker.utils import arxiv_utils, grobid

    global _REAL_GET
    if _REAL_GET is None:
        _REAL_GET = requests.get

    src = cached_fetch(cache_dir, arxiv_id, 'src')
    files = read_source_files(src)

    def fake_get(url, *args, **kwargs):
        if '/e-print/' in url:
            return _FakeResponse(src)
        raise RuntimeError(f'unexpected network access in eval harness: {url}')

    real_download_source = arxiv_utils.download_arxiv_source
    real_get_bibtex = arxiv_utils.get_bibtex_content
    real_grobid = grobid.extract_pdf_references_with_grobid_fallback

    def no_grobid(*args, **kwargs):
        return None, None

    arxiv_utils.requests.get = fake_get
    grobid.extract_pdf_references_with_grobid_fallback = no_grobid
    if mode == 'pdf':
        arxiv_utils.get_bibtex_content = lambda paper: None
    elif mode == 'bib':
        def without_bbl(aid):
            result = real_download_source(aid)
            return (result[0], result[1], None) + tuple(result[3:])
        arxiv_utils.download_arxiv_source = without_bbl

    checker = ArxivReferenceChecker(llm_config=None, enable_parallel=False)
    checker.llm_extractor = None
    checker.download_pdf = lambda paper: io.BytesIO(cached_fetch(cache_dir, arxiv_id, 'pdf'))
    error = None
    try:
        references = checker.extract_bibliography(_Paper(arxiv_id)) or []
    except Exception as exc:  # the harness must survive parser crashes
        references = []
        error = f'{type(exc).__name__}: {exc}'
    finally:
        arxiv_utils.requests.get = _REAL_GET
        arxiv_utils.download_arxiv_source = real_download_source
        arxiv_utils.get_bibtex_content = real_get_bibtex
        grobid.extract_pdf_references_with_grobid_fallback = real_grobid

    return files, references, checker.last_bibliography_extraction_method, error


def fill_rate(references, field):
    if not references:
        return 0.0
    def present(ref):
        value = ref.get(field)
        if field == 'venue':
            value = ref.get('venue') or ref.get('journal')
        return bool(value)
    return sum(1 for ref in references if present(ref)) / len(references)


def evaluate(cache_dir, only=None, dump_dir=None):
    results = []
    source_titles = {}
    for arxiv_id, mode, style, hand_count in CORPUS:
        if only and arxiv_id not in only:
            continue
        files, references, method, error = run_case(cache_dir, arxiv_id, mode)
        n_true = hand_count if hand_count is not None else true_reference_count(files)
        titles = [ref.get('title') or '' for ref in references]
        truth = bib_titles(files)
        truth_kind = 'bib'
        if mode == 'auto':
            source_titles[arxiv_id] = titles
        if truth:
            # only compare against .bib entries the paper actually cites
            cited = set()
            for name, content in files.items():
                if name.endswith('.bbl'):
                    cited.update(re.findall(r'\\bibitem\s*(?:\[(?:[^\[\]]|\[[^\]]*\])*\])?\s*%?\s*\{([^}]+)\}', content, re.S))
                    cited.update(re.findall(r'^\s*\\entry\{([^}]+)\}', content, re.M))
            true_titles = [t for k, t in truth.items() if not cited or k in cited]
        elif mode != 'auto' and source_titles.get(arxiv_id):
            true_titles = source_titles[arxiv_id]
            truth_kind = 'source-mode'
        else:
            true_titles = []
            truth_kind = '-'
        recall = title_recall(true_titles, titles)
        row = {
            'case': f'{arxiv_id}:{mode}',
            'style': style,
            'method': method or '-',
            'n_true': n_true,
            'n_extracted': len(references),
            'title_fill': round(fill_rate(references, 'title'), 3),
            'author_fill': round(fill_rate(references, 'authors'), 3),
            'year_fill': round(fill_rate(references, 'year'), 3),
            'venue_fill': round(fill_rate(references, 'venue'), 3),
            'title_acc': None if recall is None else round(recall, 3),
            'title_truth': truth_kind,
            'error': error,
        }
        results.append(row)
        if dump_dir:
            os.makedirs(dump_dir, exist_ok=True)
            with open(os.path.join(dump_dir, f"{arxiv_id.replace('/', '_')}_{mode}.json"), 'w', encoding='utf-8') as handle:
                json.dump(references, handle, indent=1, ensure_ascii=False, default=str)
        emit(format_row(row))
    return results


def format_row(row, before=None):
    def pct(value):
        return '  - ' if value is None else f'{value * 100:4.0f}'
    text = (f"{row['case']:<16} {row['style']:<38} {row['method']:<9} "
            f"{row['n_extracted']:>4}/{row['n_true']:<4} "
            f"T{pct(row['title_fill'])} A{pct(row['author_fill'])} Y{pct(row['year_fill'])} "
            f"V{pct(row['venue_fill'])} acc{pct(row['title_acc'])}")
    if before is not None:
        text = (f"{row['case']:<16} {row['style']:<38} "
                f"{before['n_extracted']:>4}/{before['n_true']:<4} acc{pct(before['title_acc'])}  ->  "
                f"{row['n_extracted']:>4}/{row['n_true']:<4} acc{pct(row['title_acc'])} "
                f"(T{pct(row['title_fill'])} A{pct(row['author_fill'])} Y{pct(row['year_fill'])} V{pct(row['venue_fill'])}) "
                f"[{row['method']}]")
    if row.get('error'):
        text += f"  ERROR {row['error'][:80]}"
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--cache-dir', default=os.path.join(REPO_ROOT, '.eval_cache'))
    parser.add_argument('--save', help='write results JSON to this path')
    parser.add_argument('--compare', help='results JSON from an earlier run to print a before/after table')
    parser.add_argument('--only', nargs='*', help='restrict to these arXiv ids')
    parser.add_argument('--dump-dir', help='write the extracted references of each case here (for spot checks)')
    args = parser.parse_args()

    logging.disable(logging.CRITICAL)
    os.makedirs(args.cache_dir, exist_ok=True)
    devnull = open(os.devnull, 'w')
    sys.stdout = devnull  # the core prints progress directly; keep the table clean
    try:
        results = evaluate(args.cache_dir, only=set(args.only) if args.only else None, dump_dir=args.dump_dir)
    finally:
        sys.stdout = sys.__stdout__
        devnull.close()

    if args.save:
        with open(args.save, 'w', encoding='utf-8') as handle:
            json.dump(results, handle, indent=1)

    total_true = sum(r['n_true'] for r in results)
    total_extracted = sum(min(r['n_extracted'], r['n_true']) for r in results)
    emit(f"\nTOTAL extracted (capped at truth): {total_extracted}/{total_true}"
          f" = {total_extracted / max(total_true, 1) * 100:.1f}%;"
          f" cases with zero references: {sum(1 for r in results if r['n_extracted'] == 0)}/{len(results)}")

    if args.compare:
        with open(args.compare, encoding='utf-8') as handle:
            before = {row['case']: row for row in json.load(handle)}
        emit('\nBEFORE -> AFTER')
        for row in results:
            if row['case'] in before:
                emit(format_row(row, before[row['case']]))


if __name__ == '__main__':
    main()
