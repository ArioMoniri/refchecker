"""Data structures of the full-text finder.

Plain dataclasses with ``to_dict`` / ``from_dict`` so the core runs without
the web UI's dependencies and results can be stored as JSON.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Dict, List, Optional

#: Bumped when the text built from the same file could differ, so stored
#: extractions made from an older text layer are not reused.
TEXT_LAYER_VERSION = 1

# --- outcome of one step ---------------------------------------------------
FOUND = 'found'
NO_RECORD = 'no_record'
UNCONFIRMED = 'unconfirmed'
NOT_OPEN_ACCESS = 'not_open_access'
NO_FULL_TEXT = 'no_full_text'
PAYWALLED = 'paywalled'
REFUSED = 'refused'
BOT_CHECK = 'bot_check'
RATE_LIMITED = 'rate_limited'
UNAVAILABLE = 'unavailable'
TIMEOUT = 'timeout'
TOO_LARGE = 'too_large'
ADDRESS_NOT_ALLOWED = 'address_not_allowed'
WRONG_TYPE = 'wrong_type'
UNREADABLE = 'unreadable'
WRONG_DOCUMENT = 'wrong_document'
ID_CONFLICT = 'identifier_conflict'
SKIPPED = 'skipped'
CANCELLED = 'cancelled'

#: The source did not give a real answer, so an open copy may still exist.
NO_ANSWER = frozenset({REFUSED, BOT_CHECK, RATE_LIMITED, UNAVAILABLE, TIMEOUT})

# --- outcome of one paper --------------------------------------------------
RESULT_FOUND = 'found'
RESULT_NOT_FOUND = 'not_found'
RESULT_COULD_NOT_CHECK = 'could_not_check'
RESULT_NEEDS_CONFIRMATION = 'needs_confirmation'
RESULT_CONFLICT = 'identifier_conflict'
RESULT_INVALID = 'invalid_input'
RESULT_CANCELLED = 'cancelled'

NO_NOTICE = 'No notice seen in the sources queried'


class _Record:
    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)  # type: ignore[call-overload]

    @classmethod
    def from_dict(cls, data: Dict[str, Any]):
        known = {item.name for item in fields(cls)}  # type: ignore[arg-type]
        return cls(**{key: value for key, value in (data or {}).items() if key in known})


@dataclass
class PaperIds(_Record):
    """Identifiers of one paper. ``spec`` is what the user typed."""

    spec: str = ''
    doi: str = ''
    pmid: str = ''
    pmcid: str = ''
    arxiv_id: str = ''
    openalex_id: str = ''
    title: str = ''
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    venue: str = ''
    resolved_by: str = ''

    def has_identifier(self) -> bool:
        return bool(self.doi or self.pmid or self.pmcid or self.arxiv_id or self.openalex_id)

    def label(self) -> str:
        return self.title or self.doi or self.pmcid or self.pmid or self.arxiv_id or self.spec


@dataclass
class StepTrace(_Record):
    """What one source answered."""

    step: str
    source: str
    status: str
    reason: str = ''
    url: str = ''
    http_status: Optional[int] = None
    bytes: Optional[int] = None
    seconds: Optional[float] = None
    cached: bool = False
    time_utc: str = ''


@dataclass
class SourceFile(_Record):
    """One stored file. ``file_id`` is the SHA-256 of its bytes."""

    file_id: str
    kind: str                       # pdf | jats | xlsx | csv
    role: str = 'main'              # main | supplement
    name: str = ''
    url: str = ''
    source: str = ''
    license: str = ''               # as reported; '' = not stated
    license_source: str = ''
    version: str = 'unknown'        # published | accepted | preprint | unknown
    version_note: str = ''
    size: int = 0
    retrieved_utc: str = ''
    identity_check: str = ''        # matched_identifier | matched_title | not_possible | user_supplied | mismatch
    pages: Optional[int] = None
    pages_without_text: List[int] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


@dataclass
class Block(_Record):
    """A piece of text with its place in the source.

    ``page`` is the 1-based index of the PDF page (not the printed number) and
    is None for sources without pages. Table cells are listed in ``cells``.
    """

    id: str
    kind: str                       # text | heading | caption | table | reference
    text: str = ''
    page: Optional[int] = None
    section: str = ''
    table_label: str = ''
    file_id: str = ''
    caption: str = ''
    footnotes: str = ''
    cells: List[Dict[str, Any]] = field(default_factory=list)
    sheet: str = ''
    notes: List[str] = field(default_factory=list)


@dataclass
class Supplement(_Record):
    """A supplementary file the article lists, whether or not it was fetched."""

    name: str
    status: str                     # fetched | not_open | unsupported_type | too_large | failed | not_requested
    reason: str = ''
    url: str = ''
    file_id: str = ''
    label: str = ''


@dataclass
class Document(_Record):
    """Text of a paper and the files it came from."""

    ids: PaperIds
    blocks: List[Block] = field(default_factory=list)
    files: List[SourceFile] = field(default_factory=list)
    supplements: List[Supplement] = field(default_factory=list)
    extraction_method: str = ''
    text_layer_version: int = TEXT_LAYER_VERSION
    warnings: List[str] = field(default_factory=list)
    notices: List[str] = field(default_factory=list)
    truncated: bool = False
    total_chars: int = 0

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'Document':
        data = dict(data)
        data['ids'] = PaperIds.from_dict(data.get('ids') or {})
        data['blocks'] = [Block.from_dict(item) for item in data.get('blocks') or []]
        data['files'] = [SourceFile.from_dict(item) for item in data.get('files') or []]
        data['supplements'] = [Supplement.from_dict(item) for item in data.get('supplements') or []]
        return cls(**{key: value for key, value in data.items() if key in {f.name for f in fields(cls)}})

    def main_file(self) -> Optional[SourceFile]:
        return next((item for item in self.files if item.role == 'main'), self.files[0] if self.files else None)

    def file(self, file_id: str) -> Optional[SourceFile]:
        return next((item for item in self.files if item.file_id == file_id), None)

    def plain_text(self, page_markers: bool = True) -> str:
        """All text in reading order; tables as tab-separated rows."""
        parts: List[str] = []
        page = None
        for block in self.blocks:
            if page_markers and block.page and block.page != page:
                page = block.page
                parts.append(f'\n[PDF page {page}]')
            if block.kind == 'heading':
                parts.append(f'\n{block.text}')
            elif block.kind == 'table':
                if block.caption:
                    parts.append(block.caption)
                parts.append(table_text(block))
                if block.footnotes:
                    parts.append(block.footnotes)
            else:
                parts.append(block.text)
        return '\n'.join(part for part in parts if part).strip()


def table_text(block: Block) -> str:
    rows: Dict[int, List[str]] = {}
    for cell in block.cells:
        rows.setdefault(cell['row'], []).append(cell['text'])
    return '\n'.join('\t'.join(rows[row]) for row in sorted(rows))


@dataclass
class FullTextResult(_Record):
    """Outcome for one paper."""

    status: str
    message: str = ''
    ids: PaperIds = field(default_factory=PaperIds)
    document: Optional[Document] = None
    trace: List[StepTrace] = field(default_factory=list)
    candidates: List[Dict[str, Any]] = field(default_factory=list)
    notice: str = NO_NOTICE
    #: file_id -> bytes of every fetched file. Never serialised.
    contents: Dict[str, bytes] = field(default_factory=dict, repr=False)

    def to_dict(self, include_document: bool = True) -> Dict[str, Any]:
        document = self.document
        payload: Dict[str, Any] = {
            'status': self.status, 'message': self.message, 'ids': self.ids.to_dict(),
            'trace': [dict(step.to_dict(), message=describe_step(step)) for step in self.trace],
            'candidates': self.candidates, 'notice': self.notice,
        }
        if document is not None:
            payload['files'] = [item.to_dict() for item in document.files]
            payload['supplements'] = [item.to_dict() for item in document.supplements]
            payload['warnings'] = list(document.warnings)
            payload['total_chars'] = document.total_chars
            payload['truncated'] = document.truncated
            payload['extraction_method'] = document.extraction_method
            if include_document:
                payload['document'] = document.to_dict()
        else:
            payload.update(files=[], supplements=[], warnings=[], total_chars=0, truncated=False, extraction_method='')
        return payload


_STEP_TEXT = {
    FOUND: 'Retrieved',
    NO_RECORD: 'No record of this paper',
    UNCONFIRMED: 'Candidates found, not confirmed',
    NOT_OPEN_ACCESS: 'Listed, but not open access',
    NO_FULL_TEXT: 'No full text in the copy it returned',
    PAYWALLED: 'Behind a paywall',
    REFUSED: 'Refused the request',
    BOT_CHECK: 'Asked for a browser check; not retried',
    RATE_LIMITED: 'Rate limited; try again later',
    UNAVAILABLE: 'Source unavailable',
    TIMEOUT: 'Timed out',
    TOO_LARGE: 'File is larger than the limit',
    ADDRESS_NOT_ALLOWED: 'Address not allowed',
    WRONG_TYPE: 'File is not a readable PDF or XML',
    UNREADABLE: 'PDF has no text layer; it may be a scan',
    WRONG_DOCUMENT: 'Returned a different document',
    ID_CONFLICT: 'Identifiers do not agree',
    SKIPPED: 'Skipped',
    CANCELLED: 'Stopped before this source was asked',
}


def describe_step(step: StepTrace) -> str:
    """One plain sentence for a trace entry; the same on every path."""
    text = _STEP_TEXT.get(step.status, step.status)
    if step.status in (REFUSED, UNAVAILABLE) and step.http_status:
        text += f' (HTTP {step.http_status})'
    return f'{text}: {step.reason}' if step.reason else text
