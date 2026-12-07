#!/usr/bin/env python3
"""
Deterministic parsers for compiled LaTeX bibliographies (``.bbl`` content).

``extract_latex_references`` in ``text_utils`` handles ACM-Reference-Format and
``\\newblock``-structured BibTeX styles.  This module adds the formats it could
not parse:

* biblatex ``.bbl`` datalists (``\\entry{key}{type}{}`` ... ``\\endentry``)
* REVTeX / apsrev ``\\bibinfo {author}`` / ``\\bibinfo {title}`` markup
* imsart ``\\bauthor`` / ``\\btitle`` markup
* ``\\bibitem`` entries without any ``\\newblock`` structure (IEEEtran quoted
  titles, utphys, physics "no title" styles, hand-written ``thebibliography``)

plus a robust ``\\bibitem`` splitter that copes with nested brackets/braces in
natbib labels and ``\\bibitem [label]{key}`` spacing.
"""

import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from refchecker.utils.latex_text import latex_to_text, strip_latex_comments

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# brace helpers
# ---------------------------------------------------------------------------

def _balanced_group(text: str, start: int, open_char: str = '{', close_char: str = '}') -> Tuple[Optional[str], int]:
    """Return (content, index_after_close) for the group opening at ``start``."""
    if start >= len(text) or text[start] != open_char:
        return None, start
    depth = 0
    i = start
    while i < len(text):
        ch = text[i]
        if ch == '\\' and i + 1 < len(text):
            i += 2
            continue
        if open_char == '[' and ch == '{':
            # skip brace groups inside an optional argument
            _, i = _balanced_group(text, i, '{', '}')
            continue
        if ch == open_char:
            depth += 1
        elif ch == close_char:
            depth -= 1
            if depth == 0:
                return text[start + 1:i], i + 1
        i += 1
    return None, start


def _skip_ws(text: str, i: int) -> int:
    while i < len(text):
        if text[i] in ' \t\r\n':
            i += 1
        elif text[i] == '%':
            # LaTeX comment / line continuation
            end = text.find('\n', i)
            i = len(text) if end < 0 else end + 1
        else:
            break
    return i


def _command_args(text: str, command_regex: str, n_args: int = 1) -> List[List[str]]:
    """All occurrences of ``\\command{a}{b}...`` (whitespace tolerant), as lists of args."""
    found = []
    for match in re.finditer(command_regex, text):
        i = match.end()
        args = []
        for _ in range(n_args):
            i = _skip_ws(text, i)
            content, nxt = _balanced_group(text, i)
            if content is None:
                break
            args.append(content)
            i = nxt
        if len(args) == n_args:
            found.append(args)
    return found


# ---------------------------------------------------------------------------
# \bibitem splitting
# ---------------------------------------------------------------------------

_BIBITEM_RE = re.compile(r'\\bibitem(?![A-Za-z@])')
_BIB_END_RE = re.compile(r'\\end\s*\{(?:thebibliography|mcitethebibliography|references)\}|\\endbibitem\b|\\bibitem(?![A-Za-z@])')


def split_bibitems(text: str) -> List[Tuple[str, str, str]]:
    """Split LaTeX bibliography text into ``(label, key, content)`` tuples.

    ``label`` is the optional argument (``''`` when absent).  Handles natbib
    labels with nested brackets/braces, ``\\bibitem [label]{key}`` spacing and
    ``%`` line continuations between the arguments.
    """
    items = []
    if not text:
        return items
    for match in _BIBITEM_RE.finditer(text):
        i = _skip_ws(text, match.end())
        label = ''
        if i < len(text) and text[i] == '[':
            content, nxt = _balanced_group(text, i, '[', ']')
            if content is None:
                continue
            label = content
            i = _skip_ws(text, nxt)
        key, nxt = _balanced_group(text, i)
        if key is None:
            continue
        end_match = _BIB_END_RE.search(text, nxt)
        end = end_match.start() if end_match else len(text)
        items.append((label.strip(), key.strip(), text[nxt:end].strip()))
    return items


def count_bibitems(text: str) -> int:
    return len(split_bibitems(text or ''))


# ---------------------------------------------------------------------------
# shared reference construction
# ---------------------------------------------------------------------------

_YEAR_RE = re.compile(r'(1[6-9]\d{2}|20\d{2})')


def _year_from_label(label: str) -> Optional[int]:
    """Year from a natbib label such as ``Vaswani et~al.(2017a)Vaswani, Shazeer``."""
    if not label:
        return None
    match = re.search(r'\((?:[^()]*?\s)?(1[6-9]\d{2}|20\d{2})[a-z]?\)', label) or \
        re.search(r'\{(1[6-9]\d{2}|20\d{2})[a-z]?\}\s*$', label)
    return int(match.group(1)) if match else None


def _identifiers_from_latex(content: str) -> Dict[str, str]:
    """DOI / arXiv id / URL from raw LaTeX entry content."""
    from refchecker.utils.plaintext_reference_parser import extract_identifiers
    urls = [a[0] for a in _command_args(content, r'\\(?:url|path|nolinkurl)\b')]
    hrefs = [a[0] for a in _command_args(content, r'\\href\b')]
    dois = [a[0] for a in _command_args(content, r'\\(?:doi|bdoi)\b')]
    eprints = [a[0] for a in _command_args(content, r'\\(?:eprint|Eprint|barxiv|arxiv)\b')]
    flat = ' '.join(urls + hrefs + [f'doi:{d}' for d in dois] + [f'arXiv:{e}' for e in eprints])
    flat = flat.replace('\\doibase', 'https://doi.org/').replace('\\_', '_').replace('\\%', '%').replace('\\#', '#')
    flat = re.sub(r'\\[A-Za-z]+\s*', '', flat).replace('{', '').replace('}', '')
    flat = re.sub(r'https://doi\.org/\s+', 'https://doi.org/', flat)
    plain = latex_to_text(content)
    ids = extract_identifiers(flat + ' ' + plain)
    # prefer an explicit \url{} over a URL sniffed from running text
    if urls:
        url = re.sub(r'\\([_%#&])', r'\1', urls[0]).strip().rstrip('.,;')
        if url.lower().startswith(('http', 'www', 'ftp')):
            ids['url'] = url if not url.lower().startswith('www') else 'http://' + url
    return ids


def _finish_reference(ref: Dict[str, Any], label: str, key: str, content: str, style: str) -> Dict[str, Any]:
    ids = _identifiers_from_latex(content)
    for field in ('doi', 'arxiv_id', 'url'):
        if not ref.get(field):
            ref[field] = ids.get(field, '')
    if ref.get('year') is None:
        ref['year'] = _year_from_label(latex_to_text(label)) or None
    venue = ref.get('venue') or ref.get('journal') or ''
    ref['journal'] = venue
    ref['venue'] = venue
    ref.setdefault('title', '')
    ref.setdefault('authors', [])
    ref['bibitem_key'] = key
    ref['bibitem_label'] = label or key
    ref['bbl_style'] = style
    ref['raw_text'] = latex_to_text(content)
    for transient in ('label', 'layout', 'list_style'):
        ref.pop(transient, None)
    return ref


# ---------------------------------------------------------------------------
# REVTeX (apsrev4-x) entries
# ---------------------------------------------------------------------------

def is_revtex_entry(content: str) -> bool:
    return bool(re.search(r'\\bibinfo\s*\{(?:author|title|journal|year)\}', content)) and \
        '\\bibinfo{person}' not in content


def parse_revtex_bibitem(label: str, key: str, content: str) -> Dict[str, Any]:
    def field(name):
        values = _command_args(content, r'\\bibinfo\s*\{' + name + r'\}')
        return values[0][0] if values else ''

    def names(role):
        result = []
        for (raw,) in _command_args(content, r'\\bibinfo\s*\{' + role + r'\}'):
            family = _command_args(raw, r'\\bibnamefont\b')
            given = _command_args(raw, r'\\bibfnamefont\b')
            if family:
                name = ' '.join(latex_to_text(g[0]) for g in given) + ' ' + ' '.join(latex_to_text(f[0]) for f in family)
            else:
                name = latex_to_text(raw)
            name = re.sub(r'\s+', ' ', name).strip(' ,')
            if name and name.lower() != 'and':
                result.append(name)
        return result

    authors = names('author') or names('editor')
    if not authors:
        collaboration = field('collaboration')
        if collaboration:
            authors = [latex_to_text(collaboration)]
    if authors and re.search(r'\\bibinfo\s*\{author\}.*?\\emph\s*\{et~?\s*al', content, re.S):
        authors.append('et al')

    year_text = field('year')
    year_match = _YEAR_RE.search(year_text or '')
    venue = field('journal') or field('booktitle') or field('series') or field('publisher') or field('school')
    ref = {
        'title': latex_to_text(field('title')).strip(' ,.'),
        'authors': authors,
        'year': int(year_match.group(1)) if year_match else None,
        'venue': latex_to_text(venue).strip(' ,.'),
        'volume': latex_to_text(field('volume')),
        'pages': latex_to_text(field('pages')),
    }
    return _finish_reference(ref, label, key, content, 'revtex')


# ---------------------------------------------------------------------------
# imsart entries
# ---------------------------------------------------------------------------

def is_imsart_entry(content: str) -> bool:
    return bool(re.search(r'\\b(?:author|title|year)\s*\{', content)) and \
        bool(re.search(r'\\begin\{b[a-z]+\}', content))


def parse_imsart_bibitem(label: str, key: str, content: str) -> Dict[str, Any]:
    def field(name):
        values = _command_args(content, r'\\b' + name + r'\b')
        return values[0][0] if values else ''

    authors = []
    for (raw,) in _command_args(content, r'\\bauthor\b'):
        surname = ' '.join(latex_to_text(a[0]) for a in _command_args(raw, r'\\bsnm\b'))
        given = ' '.join(latex_to_text(a[0]) for a in _command_args(raw, r'\\bfnm\b'))
        particle = ' '.join(latex_to_text(a[0]) for a in _command_args(raw, r'\\bparticle\b'))
        suffix = ' '.join(latex_to_text(a[0]) for a in _command_args(raw, r'\\bsuffix\b'))
        if surname or given:
            name = ' '.join(part for part in (given, particle, surname, suffix) if part)
        else:
            name = latex_to_text(raw)
        name = re.sub(r'\s+', ' ', name).strip(' ,')
        if name:
            authors.append(name)
    year_match = _YEAR_RE.search(field('year') or '')
    venue = field('journal') or field('booktitle') or field('series') or field('publisher')
    ref = {
        'title': latex_to_text(field('title')).strip(' ,.'),
        'authors': authors,
        'year': int(year_match.group(1)) if year_match else None,
        'venue': latex_to_text(venue).strip(' ,.'),
    }
    return _finish_reference(ref, label, key, content, 'imsart')


# ---------------------------------------------------------------------------
# entries without \newblock structure
# ---------------------------------------------------------------------------

_EMPH_RE = re.compile(r'\\(?:emph|textit|textsl)\s*\{|\{\s*\\(?:em|it|sl|itshape|slshape)\b')


def _emphasised_segments(content: str) -> List[Tuple[str, str]]:
    """``(emphasised text, raw LaTeX that follows it)`` for each emphasis group."""
    segments = []
    for match in _EMPH_RE.finditer(content):
        brace = content.rfind('{', match.start(), match.end())
        group, end = _balanced_group(content, brace)
        if group is None:
            continue
        group = re.sub(r'^\s*\\(?:em|it|sl|itshape|slshape)\b', '', group)
        text = latex_to_text(group).strip(' ,.')
        if text:
            segments.append((text, content[end:end + 40]))
    return segments


def parse_unstructured_bibitem(label: str, key: str, content: str) -> Dict[str, Any]:
    """Parse a ``\\bibitem`` body that has no ``\\newblock`` / ``\\bibinfo`` markup."""
    from refchecker.utils.plaintext_reference_parser import (
        clean_venue, looks_like_author_list, parse_reference_text, split_author_names,
    )

    content = strip_latex_comments(content)
    content = re.sub(r'\\(?:vspace|hspace|vskip|hskip)\*?\s*\{[^{}]*\}', ' ', content)
    plain = latex_to_text(content)
    ref = parse_reference_text(plain, strip_label=False)
    ref.pop('extraction_confidence', None)
    ref.pop('extraction_method', None)
    layout = ref.get('layout')

    emphasised = _emphasised_segments(content)
    if emphasised:
        emph_text, following = emphasised[0]
        position = plain.find(emph_text)
        before = plain[:position].strip() if position >= 0 else ''
        after = plain[position + len(emph_text):].strip() if position >= 0 else ''
        if layout == 'quoted-title':
            # IEEEtran / utphys: ``Title,'' in \emph{Venue}
            if position > plain.find(ref['title']) >= 0:
                ref['venue'] = emph_text
        elif position >= 0:
            authors_part = before.rstrip(' ,.;:')
            authors_part = re.sub(r',?\s*(?:in|In)$', '', authors_part)
            volume_follows = bool(re.match(r'[\s,.]*(?:\{?\\(?:bf|textbf)\b|\(?\d|vol)', following, re.I))
            if not authors_part or looks_like_author_list(authors_part):
                ref['authors'] = split_author_names(authors_part) if authors_part else []
                if volume_follows and len(emph_text.split()) <= 8:
                    # physics "no title" style: Authors, {\it Journal} {\bf 12}, 34 (1986)
                    ref['title'] = ''
                    ref['venue'] = emph_text
                else:
                    ref['title'] = emph_text
                    ref['venue'] = clean_venue(after, ref.get('year'))
            else:
                # Authors, Title, {\it Venue} ...
                head = parse_reference_text(before, strip_label=False)
                if head.get('authors'):
                    ref['authors'] = head['authors']
                    title = head.get('title') or ''
                    if head.get('venue') and head.get('layout') in ('comma', 'sentence'):
                        tail = head['venue']
                        if tail and tail.lower() not in title.lower():
                            title = f"{title}, {tail}" if head['layout'] == 'comma' and title else (title or tail)
                    ref['title'] = title.strip(' ,.')
                    ref['venue'] = emph_text
    return _finish_reference(ref, label, key, content, 'unstructured')


def parse_special_bibitem(label: str, key: str, content: str) -> Optional[Dict[str, Any]]:
    """Parse bibitem styles ``extract_latex_references`` has no native support for.

    Returns ``None`` when the entry should go through the regular
    ACM / ``\\newblock`` parsing instead.
    """
    try:
        if is_revtex_entry(content):
            return parse_revtex_bibitem(label, key, content)
        if is_imsart_entry(content):
            return parse_imsart_bibitem(label, key, content)
        if '\\bibfield{' in content or '\\bibinfo{' in content:
            return None  # ACM-Reference-Format
        if not re.search(r'\\newblock\b', content):
            return parse_unstructured_bibitem(label, key, content)
    except Exception as exc:  # never let one malformed entry abort the bibliography
        logger.debug("Special bibitem parsing failed for %s: %s", key, exc)
    return None


# ---------------------------------------------------------------------------
# biblatex datalist (.bbl written by biber / biblatex)
# ---------------------------------------------------------------------------

def is_biblatex_datalist(text: str) -> bool:
    """True for a biblatex-generated ``.bbl`` (``\\entry{...}`` ... ``\\endentry``)."""
    if not text:
        return False
    return bool(re.search(r'\\entry\s*\{[^{}]+\}\s*\{[^{}]*\}', text)) and '\\endentry' in text


def _biblatex_names(block: str, role: str) -> List[str]:
    match = re.search(r'\\name\s*\{' + role + r'\}\s*\{\d+\}\s*\{[^{}]*\}\s*\{', block)
    if not match:
        return []
    body, _ = _balanced_group(block, match.end() - 1)
    if body is None:
        return []
    names = []
    # biblatex >= 3: {{hash=...}{% family={X}, given={Y}, prefix={van}}}%
    for person in re.finditer(r'\{\{[^{}]*\}\s*\{', body):
        fields_text, _ = _balanced_group(body, person.end() - 1)
        if fields_text is None:
            continue
        parts = {}
        for field_match in re.finditer(r'(?<![a-z])(family|given|prefix|suffix)\s*=\s*\{', fields_text):
            value, _ = _balanced_group(fields_text, field_match.end() - 1)
            if value is not None and field_match.group(1) not in parts:
                parts[field_match.group(1)] = latex_to_text(value.replace('\\bibnamedelima', ' ').replace(
                    '\\bibnamedelimb', ' ').replace('\\bibnamedelimi', ' ').replace('\\bibinitperiod', '.').replace(
                    '\\bibinitdelim', ' ').replace('\\bibinithyphendelim', '.-').replace('\\bibrangedash', '-'))
        if parts:
            name = ' '.join(parts[k] for k in ('given', 'prefix', 'family', 'suffix') if parts.get(k))
            if name:
                names.append(re.sub(r'\s+', ' ', name).strip())
    if names:
        return names
    # biblatex < 3 (bibtex backend): {{hash}{Family}{F.}{Given}{G.}{prefix}{p.}{suffix}{s.}}
    i = 0
    while i < len(body):
        if body[i] == '{':
            person, nxt = _balanced_group(body, i)
            if person is None:
                break
            groups, j = [], 0
            while j < len(person):
                if person[j] == '{':
                    group, j2 = _balanced_group(person, j)
                    if group is None:
                        break
                    groups.append(group)
                    j = j2
                else:
                    j += 1
            if len(groups) >= 4:
                offset = 1 if len(groups) >= 9 else 0
                family = groups[offset]
                given = groups[offset + 2] if len(groups) > offset + 2 else ''
                prefix = groups[offset + 4] if len(groups) > offset + 4 else ''
                clean = lambda value: latex_to_text(value.replace('\\bibnamedelima', ' ').replace(
                    '\\bibnamedelimb', ' ').replace('\\bibnamedelimi', ' ').replace('\\bibinitperiod', '.').replace(
                    '\\bibinitdelim', ' '))
                name = ' '.join(part for part in (clean(given), clean(prefix), clean(family)) if part)
                if name:
                    names.append(re.sub(r'\s+', ' ', name).strip())
            i = nxt
        else:
            i += 1
    return names


def _biblatex_field(block: str, name: str) -> str:
    match = re.search(r'\\field\s*\{' + name + r'\}\s*\{', block)
    if not match:
        return ''
    value, _ = _balanced_group(block, match.end() - 1)
    return value or ''


def _biblatex_verb(block: str, name: str) -> str:
    match = re.search(r'\\verb\s*\{' + name + r'\}\s*\n?\s*\\verb\s+(.*?)\s*\n?\s*\\endverb', block, re.S)
    return match.group(1).strip() if match else ''


def _biblatex_list(block: str, name: str) -> str:
    match = re.search(r'\\list\s*\{' + name + r'\}\s*\{\d+\}\s*\{', block)
    if not match:
        return ''
    body, _ = _balanced_group(block, match.end() - 1)
    if not body:
        return ''
    items = []
    i = 0
    while i < len(body):
        if body[i] == '{':
            item, nxt = _balanced_group(body, i)
            if item is None:
                break
            items.append(latex_to_text(item))
            i = nxt
        else:
            i += 1
    return ', '.join(item for item in items if item)


def _biblatex_text(value: str) -> str:
    value = value.replace('\\bibrangedash', '-').replace('\\bibinitperiod', '.').replace('\\bibinitdelim', ' ')
    value = re.sub(r'\\bibnamedelim[a-z]', ' ', value)
    return latex_to_text(value)


def parse_biblatex_datalist(text: str) -> List[Dict[str, Any]]:
    """Parse a biblatex ``.bbl`` datalist into reference dicts (one per unique key)."""
    references: List[Dict[str, Any]] = []
    seen = set()
    for match in re.finditer(r'\\entry\s*\{([^{}]+)\}\s*\{([^{}]*)\}\s*\{([^{}]*)\}', text or ''):
        key, entry_type, options = match.group(1).strip(), match.group(2).strip().lower(), match.group(3)
        end = text.find('\\endentry', match.end())
        block = text[match.end(): end if end >= 0 else len(text)]
        if key in seen or entry_type in ('set', 'xdata') or 'skipbib' in options:
            continue
        seen.add(key)

        authors = _biblatex_names(block, 'author')
        if not authors:
            authors = _biblatex_names(block, 'editor')
        if not authors:
            organisation = _biblatex_list(block, 'organization') or _biblatex_list(block, 'institution')
            label_name = _biblatex_field(block, 'labelname')
            if label_name:
                authors = [_biblatex_text(label_name)]
            elif organisation and entry_type in ('misc', 'online', 'manual', 'report', 'software'):
                authors = [organisation]
        if re.search(r'\\true\s*\{more(?:author|labelname)\}', block) and authors and authors[-1] != 'et al':
            authors.append('et al')
        authors = [a for a in authors if a and a.lower() not in ('others',)] or authors

        title = _biblatex_text(_biblatex_field(block, 'title'))
        subtitle = _biblatex_text(_biblatex_field(block, 'subtitle'))
        if subtitle and subtitle.lower() not in title.lower():
            title = f'{title}: {subtitle}'

        year = None
        for candidate in (_biblatex_field(block, 'year'), _biblatex_field(block, 'date'),
                          _biblatex_field(block, 'labelyear'), _biblatex_field(block, 'eventyear')):
            year_match = _YEAR_RE.search(candidate or '')
            if year_match:
                year = int(year_match.group(1))
                break

        venue = ''
        for name in ('journaltitle', 'booktitle', 'eventtitle', 'series', 'maintitle', 'howpublished'):
            venue = _biblatex_text(_biblatex_field(block, name))
            if venue:
                break
        publisher = _biblatex_list(block, 'publisher') or _biblatex_list(block, 'institution') or \
            _biblatex_list(block, 'organization')

        doi = _biblatex_verb(block, 'doi')
        doi = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', doi, flags=re.I)
        url = _biblatex_verb(block, 'url') or _biblatex_verb(block, 'urlraw')
        eprint = _biblatex_verb(block, 'eprint') or _biblatex_text(_biblatex_field(block, 'eprint'))
        eprint_type = _biblatex_text(_biblatex_field(block, 'eprinttype')).lower()
        arxiv_id = ''
        if eprint and (eprint_type in ('arxiv', '') and re.match(r'^(?:\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})', eprint)):
            arxiv_id = re.sub(r'v\d+$', '', eprint)
        if not arxiv_id and url:
            arxiv_match = re.search(r'arxiv\.org/(?:abs|pdf)/(\d{4}\.\d{4,5})', url, re.I)
            if arxiv_match:
                arxiv_id = arxiv_match.group(1)
        if not venue and arxiv_id:
            venue = 'arXiv'
        if not venue and publisher and entry_type not in ('book', 'collection'):
            venue = publisher
        if not url:
            if arxiv_id:
                url = f'https://arxiv.org/abs/{arxiv_id}'
            elif doi:
                url = f'https://doi.org/{doi}'

        if not title and not authors:
            continue

        ref_type = 'other'
        if arxiv_id or 'arxiv' in (url or '').lower():
            ref_type = 'arxiv'
        elif url or doi:
            ref_type = 'non-arxiv'

        raw_parts = [', '.join(authors), title, venue, str(year) if year else '']
        references.append({
            'title': title,
            'authors': authors,
            'year': year,
            'journal': venue,
            'venue': venue,
            'doi': doi,
            'url': url,
            'arxiv_id': arxiv_id,
            'type': ref_type,
            'publisher': publisher,
            'volume': _biblatex_text(_biblatex_field(block, 'volume')),
            'pages': _biblatex_text(_biblatex_field(block, 'pages')),
            'bibtex_key': key,
            'bibitem_key': key,
            'bibtex_type': entry_type,
            'bbl_style': 'biblatex',
            'raw_text': '. '.join(part for part in raw_parts if part),
        })
    logger.debug("Parsed %d biblatex datalist entries", len(references))
    return references


def is_compiled_latex_bibliography(text: str) -> bool:
    """True when ``text`` is a compiled LaTeX bibliography the deterministic parsers handle.

    Covers ``thebibliography``-style ``\\bibitem`` lists (any environment name,
    e.g. utphys' ``mcitethebibliography``) and biblatex datalists.  Shared by the
    CLI, bulk and WebUI paths to route ``.bbl`` content to
    ``extract_latex_references``.
    """
    if not text:
        return False
    if is_biblatex_datalist(text):
        return True
    return '\\bibitem' in text and count_bibitems(text) > 0
