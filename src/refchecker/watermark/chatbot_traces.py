"""Find leftover chatbot text: things a chatbot adds that people do not type.

This is a plain text search, not a model and not a probability. It looks for
three kinds of trace and quotes each one exactly:

``token``        citation codes that chatbot interfaces leave behind when text
                 is copied (``oaicite``, ``turn0search1`` ...)
``link``         links that carry a chatbot's own tracking label
                 (``utm_source=chatgpt.com``)
``phrase``       sentences a chatbot addresses to its user ("As an AI language
                 model, I ...", "Certainly, here is ...")
``placeholder``  unfilled blanks such as "[Insert your data here]"

``strong`` traces have practically no other explanation; ``check`` traces do
(journal templates, interview transcripts) and are only worth a look.

A trace says that this spot was copied from a chatbot, or that a chatbot
supplied the link. It does not say how much of the text a chatbot wrote or
whether that was allowed. Finding none means nothing: they are easily removed.

To keep false alarms low, wording inside quotation marks is skipped (papers
about chatbots quote these phrases), and the phrases must be in the first
person or addressed to the reader.
"""

import logging
import re
import unicodedata
from bisect import bisect
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LEVEL_STRONG = "strong"
LEVEL_CHECK = "check"

NOTE = (
    "A trace means that this spot was probably copied from a chatbot, or that a chatbot supplied "
    "the link, unless it says that it can have another cause. It does not show how much of the text a chatbot wrote, or whether that was "
    "allowed. Finding none means nothing, because traces are easily removed."
)

#: Papers that study chatbots print example answers without quotation marks, so
#: there the sentences are only worth a look. Codes and links stay strong.
_ABOUT_CHATBOTS = re.compile(r"\b(?:ChatGPT|GPT-?[345]\w*|LLMs?|chatbots?|language models?)\b", re.I)
_ABOUT_CHATBOTS_MIN = 15
ABOUT_CHATBOTS_NOTE = (
    "This document writes about chatbots, so these sentences can be printed examples. "
)

_KINDS = {
    "token": "Chatbot citation code",
    "link": "Link copied from a chatbot",
    "phrase": "Sentence a chatbot writes to its user",
    "placeholder": "Unfilled blank",
}

_AI = r"(?:AI|artificial intelligence|large language)"
#: (kind, level, pattern). Patterns run on text whose line breaks are single
#: spaces, so " ?" is allowed where a PDF may have wrapped a link.
_RULES: Tuple[Tuple[str, str, "re.Pattern[str]"], ...] = tuple(
    (kind, level, re.compile(pattern, flags)) for kind, level, pattern, flags in (
        ("token", LEVEL_STRONG, r":?contentReference ?\[ ?oaicite ?: ?\d+ ?\](?:\{index=\d+\})?|\boaicite:\d+", 0),
        ("token", LEVEL_STRONG, r"(?:\bcite|\b)turn\d{1,3}(?:search|view|news|image|file|fetch|academia|reddit)\d{1,3}\b", 0),
        ("token", LEVEL_STRONG, r"\u3010\d+(?::\d+)?\u2020[^\u3011]{0,80}\u3011", 0),
        ("token", LEVEL_STRONG, r"\[cite_start\]", 0),
        # Authors also type "[cite: 12]" as a note to themselves.
        ("token", LEVEL_CHECK, r"\[cite: ?\d+(?:, ?\d+)*\]", 0),
        ("token", LEVEL_STRONG, r"\[attached_file:\d+\]|\bgrok_card\b|\{\"attribution\":\{\"attributableIndex\"", 0),
        ("link", LEVEL_STRONG,
         r"(?:https?://[^\s<>\"]{1,300} ?)?[?&](?:amp;)?(?:utm_ ?source ?= ?(?:chatgpt ?\. ?com|openai|copilot ?\. ?com)"
         r"|referrer ?= ?grok ?\. ?com)\b", re.I),
        ("phrase", LEVEL_STRONG,
         rf"\bas an? {_AI}(?: language)?(?: model| assistant| chatbot)?(?: developed by \w+)?,? "
         r"I(?:'m| am| do| don't| cannot| can't| can| have| would| must)\b", re.I),
        ("phrase", LEVEL_STRONG, rf"\bI(?: am|'m) (?:just |only |merely )?an? {_AI}(?: language)? (?:model|assistant)\b"
         r"(?! (?:research|develop|engineer|specialist|expert|user|train(?:er|ing)|compan|vendor)\w*)", re.I),
        ("phrase", LEVEL_STRONG,
         r"\bas of my (?:last|latest|most recent) (?:(?:knowledge |training )(?:data )?(?:update|cut-?off)|cut-?off)\b", re.I),
        # A nurse can say this of a course, a registrar of a list.
        ("phrase", LEVEL_CHECK, r"\bas of my (?:last|latest|most recent) (?:data )?(?:update|training)\b", re.I),
        # Interviewed staff say this too; a chatbot often names itself with it.
        *(("phrase", level,
           r"\bI (?:do not|don't|cannot|can't) (?:have access to|access|browse) (?:the )?"
           r"(?:real-?time (?:data|information|updates)|current events|patient-specific (?:data|information))\b" + named, re.I)
          for level, named in ((LEVEL_STRONG, r"(?=[^.!?]{0,80}\b(?:AI|language model)\b)"), (LEVEL_CHECK, ""))),
        ("phrase", LEVEL_STRONG,
         r"\bhere(?:'s| is) (?:an?|the|your) (?:\w+ )?(?:revised |polished |rewritten |improved |edited |possible )"
         r"[\w ,]{0,40}?(?:for|of) your (?:topic|text|paragraph|abstract|introduction|section|sentence|manuscript|paper|essay)\b", re.I),
        # Also said in interviews, which are printed without quotation marks.
        ("phrase", LEVEL_CHECK, r"\b(?:Certainly|Sure|Absolutely|Of course)[!,.]? [Hh]ere(?:'s| is| are) (?:an?|the|your|some|my)\b", 0),
        ("phrase", LEVEL_STRONG, r"(?:(?<=[.!?:] )|^)Regenerate response(?= [A-Z\d]| ?$)", 0),
        ("phrase", LEVEL_CHECK,
         r"\b(?:Would you like me to|Let me know if you(?:'d| would) like(?: me to| any| more| further))\b", re.I),
        ("phrase", LEVEL_CHECK, r"\bI hope this helps[!.]", re.I),
        ("placeholder", LEVEL_CHECK,
         r"\[(?:Insert|Your|Add)\b(?![^\]]{0,60}\b(?:fig(?:ure|s)?|tables?|images?|photos?|pictures?|equations?|"
         r"schemes?|box|chart|graph|video|appendix|supplement\w*|footnote)\b)[^\]]{2,80}\]", re.I),
        ("placeholder", LEVEL_CHECK, r"\b(?:INSERT|PASTE)_[A-Z0-9_]{3,60}\b", 0),
    )
)
_LINK_RULE = next(rule for rule in _RULES if rule[0] == "link")

_CONTEXT = 110
_MAX_ITEMS = 40
_QUOTE_WINDOW = 300


def _normalise(text: str) -> Tuple[str, List[int]]:
    """Text with ligatures and curly apostrophes made plain and whitespace runs
    collapsed, plus the original offset of every character."""
    out: List[str] = []
    where: List[int] = []
    space = True
    for i, ch in enumerate(text):
        if ch.isspace():
            if not space:
                out.append(" ")
                where.append(i)
                space = True
            continue
        if ch in "\u2019\u2018\u02bc":
            ch = "'"
        elif ch in "\u00ad\u200b\u200c\u200d\ufeff":
            continue                       # soft hyphens and invisible characters
        elif ord(ch) > 0x2fff and ch not in "\u3010\u3011" or 0xfb00 <= ord(ch) <= 0xfb06:
            ch = unicodedata.normalize("NFKC", ch)
        for c in ch:
            out.append(c)
            where.append(i)
        space = False
    return "".join(out), where


def _is_quoted(text: str, start: int, end: int) -> bool:
    """Whether the match sits inside quotation marks in its own neighbourhood."""
    before = text[max(0, start - _QUOTE_WINDOW):start]
    after = text[end:end + _QUOTE_WINDOW]
    for opening, closing in (("\u201c", "\u201d"), ("\u00ab", "\u00bb"), ("\u201e", "\u201c")):
        if before.rfind(opening) > before.rfind(closing) and closing in after:
            return True
    # Straight quotes do not show direction: an odd number before the match,
    # in the same sentence run, means one is open.
    return before.count('"') % 2 == 1 and '"' in after


def _quote(text: str, start: int, end: int) -> str:
    left = text.rfind(" ", 0, max(0, start - _CONTEXT)) + 1 if start > _CONTEXT else 0
    for stop in (". ", "! ", "? "):        # prefer to begin at a sentence
        cut = text.rfind(stop, left, start)
        if cut != -1:
            left = max(left, cut + 2)
    right = text.find(" ", min(len(text), end + _CONTEXT))
    right = len(text) if right == -1 else right
    for stop in (". ", "! ", "? "):
        cut = text.find(stop, end, right)
        if cut != -1:
            right = min(right, cut + 1)
    return ("" if left == 0 or text[left - 2:left - 1] in ".!?" else "…") + text[left:right].strip()


def find_traces(text: Optional[str]) -> Tuple[List[Dict[str, object]], int]:
    """``(traces, number skipped because they were in quotation marks)``."""
    raw = text or ""
    norm, where = _normalise(raw)
    norm = norm.rstrip()
    found: List[Dict[str, object]] = []
    taken: List[Tuple[int, int]] = []
    skipped = 0
    for kind, level, pattern in _RULES:
        for m in pattern.finditer(norm):
            start, end = m.span()
            # The spans in ``taken`` are sorted and do not overlap each other.
            at = bisect(taken, (start, end))
            if (at and taken[at - 1][1] > start) or (at < len(taken) and taken[at][0] < end):
                continue
            taken.insert(at, (start, end))
            if kind != "link" and _is_quoted(norm, start, end):
                skipped += 1
                continue
            found.append({
                "kind": kind, "label": _KINDS[kind], "level": level,
                "match": m.group(0).strip()[:300], "quote": _quote(norm, start, end)[:500],
                "line": 1, "_at": start,
            })
    found.sort(key=lambda item: item["_at"])
    line = counted = 0
    for item in found:
        position = where[item.pop("_at")]
        line += raw.count("\n", counted, position)
        counted = position
        item["line"] = line + 1
    return found, skipped


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", _normalise(text)[0])


def _locate_pages(reader, items: List[Dict[str, object]]) -> None:
    """Set ``page`` on every trace that can be found again on a PDF page."""
    wanted: Dict[str, List[Dict[str, object]]] = {}
    for item in items:
        wanted.setdefault(_squash(str(item["match"])), []).append(item)
    for number, page in enumerate(reader.pages, start=1):
        if not any(wanted.values()):
            return
        try:
            content = _squash(page.extract_text() or "")
        except Exception:  # noqa: BLE001 — one unreadable page
            continue
        for needle, waiting in wanted.items():
            for _ in range(min(content.count(needle), len(waiting))):
                waiting.pop(0)["page"] = number


def _link_annotations(reader) -> List[Tuple[int, str]]:
    """``(page, address)`` for clickable links; their address is often not
    printed, so the text alone would miss it."""
    out: List[Tuple[int, str]] = []
    for number, page in enumerate(reader.pages, start=1):
        try:
            for ref in page.get("/Annots") or []:
                action = ref.get_object().get("/A")
                uri = action.get_object().get("/URI") if action is not None else None
                if uri:
                    out.append((number, str(uri)))
        except Exception:  # noqa: BLE001
            continue
    return out


def check_document(text: Optional[str], pdf_path: Optional[str] = None) -> Dict[str, object]:
    """Search one document. Always returns a storable dict with a ``status`` of
    ``found`` (a strong trace), ``check`` (only weaker ones), ``none`` or
    ``not_checkable``."""
    reader = None
    if pdf_path:
        try:
            from pypdf import PdfReader
            reader = PdfReader(pdf_path)
        except Exception as exc:  # noqa: BLE001 — the text can still be searched
            logger.debug("Chatbot traces: PDF not readable (%s)", type(exc).__name__)

    items, skipped = find_traces(text)
    note = NOTE
    phrases = [i for i in items if i["kind"] == "phrase"]
    if phrases and sum(1 for _ in _ABOUT_CHATBOTS.finditer(text or "")) >= _ABOUT_CHATBOTS_MIN:
        note = ABOUT_CHATBOTS_NOTE + NOTE
        for item in phrases:
            item["level"] = LEVEL_CHECK
    if reader is not None:
        try:
            _locate_pages(reader, items)
            printed = {_squash(str(i["match"])).lower() for i in items if i["kind"] == "link"}
            for page, uri in _link_annotations(reader):
                key = _squash(uri).lower()
                if _LINK_RULE[2].search(uri) and not any(p in key or key in p for p in printed):
                    printed.add(key)
                    items.append({"kind": "link", "label": _KINDS["link"], "level": LEVEL_STRONG,
                                  "match": uri[:300], "quote": uri[:500], "page": page,
                                  "hidden_link": True})
        except Exception as exc:  # noqa: BLE001
            logger.debug("Chatbot traces: PDF scan incomplete (%s)", type(exc).__name__)

    words = len((text or "").split())
    base: Dict[str, object] = {"items": items[:_MAX_ITEMS], "total": len(items),
                               "quoted_skipped": skipped, "words_searched": words, "note": note}
    if not words and not items:
        return dict(base, status="not_checkable", detail="There was no text to search.")
    if any(i["level"] == LEVEL_STRONG for i in items):
        return dict(base, status="found")
    return dict(base, status="check" if items else "none")


def location(item: Dict[str, object]) -> str:
    if item.get("page"):
        return f"page {item['page']}" + (" (link address, not printed)" if item.get("hidden_link") else "")
    return f"line {item['line']} of the extracted text" if item.get("line") else "location unknown"


def describe_lines(result: Dict[str, object]) -> List[str]:
    """Report lines shared by the CLI and every export."""
    status = result.get("status")
    items = result.get("items") or []
    if status == "not_checkable":
        return [f"Leftover chatbot text: not checked. {result.get('detail') or ''}".strip()]
    if status == "none":
        lines = [f"Leftover chatbot text: none found in {result.get('words_searched')} words."]
    else:
        n = result.get("total") or len(items)  # type: ignore[arg-type]
        head = "FOUND" if status == "found" else "worth a look"
        lines = [f"Leftover chatbot text: {head} ({n} place{'s' if n != 1 else ''})"]
        for item in items:  # type: ignore[union-attr]
            weak = "" if item.get("level") == LEVEL_STRONG else " (can have another cause)"
            lines.append(f"  {item.get('label')}{weak}, {location(item)}: \"{item.get('quote')}\"")
        if n > len(items):  # type: ignore[arg-type]
            lines.append(f"  ... and {n - len(items)} more")  # type: ignore[operator,arg-type]
    if result.get("quoted_skipped"):
        lines.append(f"  {result['quoted_skipped']} more in quotation marks, not counted.")
    lines.append(f"  {result.get('note')}")
    return lines
