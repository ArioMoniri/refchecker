"""Small LLM tasks around a check: locating citing sentences and suggesting papers.

Both take text from the paper, so it is fenced as data, and neither answer is
used as it comes: sentences must occur in the paper, and suggested papers must
be confirmed in a database by the caller.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, List, Optional

from refchecker.llm.completion import complete, provider_id
from refchecker.llm.untrusted import UNTRUSTED_NOTE, cut_note, fence_untrusted, one_line

logger = logging.getLogger(__name__)

#: Longest paper text sent in one request (about 50,000 tokens); a local
#: server usually has a much smaller context window.
MAX_PAPER_CHARS = 200_000
MAX_PAPER_CHARS_LOCAL = 48_000
REFERENCES_PER_REQUEST = 60
MAX_REQUESTS = 3

CONTEXT_SYSTEM = (
    'You find the sentences of a paper in which given references are cited. '
    'Copy each sentence exactly as it stands in the paper. Do not shorten, correct or join sentences. '
    'Leave out a reference when you cannot tell where it is cited. '
    + UNTRUSTED_NOTE + '\n\n'
    'Answer with a JSON array only: [{"ref_id": "3", "sentences": ["..."]}], at most 3 sentences for each '
    'reference. Answer [] when you find none.'
)

SUGGEST_SYSTEM = (
    'You name published academic papers from memory. Name only papers you are confident exist. '
    'Never make up a title, an author or an identifier: use null for a field you do not know. '
    'Answer [] when you know none; that is a good answer. '
    + UNTRUSTED_NOTE + '\n\n'
    'Answer with a JSON array only. Each object has: title, authors (array), year (number or null), venue, '
    'doi (or null), arxiv_id (or null), reason (one short sentence).'
)


def paper_limit(provider: str) -> int:
    return MAX_PAPER_CHARS_LOCAL if provider == 'vllm' else MAX_PAPER_CHARS


def json_objects(text: str) -> List[Dict[str, Any]]:
    """The objects of the first JSON array in an answer; empty when there is none."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r'\[', text or ''):
        try:
            value, _end = decoder.raw_decode(text, match.start())
        except ValueError:
            continue
        if isinstance(value, list) and (not value or any(isinstance(item, dict) for item in value)):
            return [item for item in value if isinstance(item, dict)]
    return []


def _comparable(text: str) -> str:
    return ''.join(char for char in text.casefold() if char.isalnum())


def find_citing_sentences(provider: Any, paper_text: str, references: List[Dict[str, Any]]) -> Dict[str, List[str]]:
    """Sentences of *paper_text* citing each reference, by ``ref_id``.

    *references* have ``ref_id``, ``title``, ``first_author`` and ``year``.
    A returned sentence that does not occur in the paper is dropped.
    """
    limit = paper_limit(provider_id(provider))
    if len(paper_text) > limit:
        logger.info('Only the first %d of %d characters are searched for citing sentences', limit, len(paper_text))
    if len(references) > REFERENCES_PER_REQUEST * MAX_REQUESTS:
        logger.info('Citing sentences are searched for %d of %d references',
                    REFERENCES_PER_REQUEST * MAX_REQUESTS, len(references))
    paper = fence_untrusted(cut_note(paper_text, limit), 'PAPER')
    in_paper = _comparable(paper_text)
    found: Dict[str, List[str]] = {}
    for start in range(0, min(len(references), REFERENCES_PER_REQUEST * MAX_REQUESTS), REFERENCES_PER_REQUEST):
        listed = references[start:start + REFERENCES_PER_REQUEST]
        lines = '\n'.join(
            f"ref_id={ref['ref_id']} | {one_line(ref['first_author'], 80)} ({one_line(ref['year'], 10)}) | {one_line(ref['title'], 140)}"
            for ref in listed)
        reply = complete(provider, CONTEXT_SYSTEM, f"{paper}\n\n{fence_untrusted(lines, 'REFERENCES')}", flow='context')
        known = {str(ref['ref_id']) for ref in listed}
        for item in json_objects(reply.text):
            ref_id, sentences = str(item.get('ref_id')), item.get('sentences')
            if ref_id not in known or not isinstance(sentences, list):
                continue
            real = [' '.join(sentence.split()) for sentence in sentences
                    if isinstance(sentence, str) and len(_comparable(sentence)) >= 12 and _comparable(sentence) in in_paper]
            if real:
                found[ref_id] = real[:3]
    return found


def _paper_candidates(text: str, limit: int) -> List[Dict[str, Any]]:
    candidates = []
    for item in json_objects(text)[:limit]:
        title = item.get('title')
        if not isinstance(title, str) or not title.strip():
            continue
        authors = item.get('authors')
        doi, arxiv_id = item.get('doi'), item.get('arxiv_id')
        candidates.append({
            'title': one_line(title), 'authors': [str(name) for name in authors] if isinstance(authors, list) else [],
            'year': item.get('year') if isinstance(item.get('year'), int) else None,
            'venue': item.get('venue') if isinstance(item.get('venue'), str) else None,
            'doi': doi if isinstance(doi, str) and doi.startswith('10.') else None,
            'arxiv_id': arxiv_id if isinstance(arxiv_id, str) and arxiv_id.strip() else None,
            'reason': one_line(item.get('reason'), 300) or None,
        })
    return candidates


def suggest_intended_paper(provider: Any, reference: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Up to three papers a wrong citation may have meant. Not yet confirmed to exist."""
    authors = reference.get('authors')
    cited = '\n'.join((
        f"Title: {one_line(reference.get('title'), 400)}",
        f"Authors: {one_line(', '.join(map(str, authors[:10])) if isinstance(authors, list) else authors, 400)}",
        f"Year: {one_line(reference.get('year')) or 'unknown'}",
        f"Venue: {one_line(reference.get('venue'), 200) or 'unknown'}"))
    user = ('The reference below could not be matched. Some of its fields may be wrong. '
            'Which published papers, at most 3, did the author probably mean?\n\n' + fence_untrusted(cited, 'REFERENCE'))
    return _paper_candidates(complete(provider, SUGGEST_SYSTEM, user, flow='suggest').text, 3)


def suggest_similar_papers(provider: Any, title: Optional[str], references: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Up to five papers on the topic of a paper. Not yet confirmed to exist."""
    rows = []
    for ref in references[:15]:
        authors = ref.get('authors')
        rows.append(' | '.join(filter(None, (
            one_line(ref.get('title'), 200), one_line(ref.get('year')),
            one_line(', '.join(map(str, authors[:3])), 120) if isinstance(authors, list) else ''))))
    paper = f"Title: {one_line(title, 400) or 'unknown'}\nCites:\n" + '\n'.join(rows)
    user = ('Which other papers, at most 5, are about the same specific topic as the paper below? '
            'Leave out reporting guidelines and general methods papers, which fit any paper.\n\n'
            + fence_untrusted(paper, 'PAPER'))
    return _paper_candidates(complete(provider, SUGGEST_SYSTEM, user, flow='suggest').text, 5)
