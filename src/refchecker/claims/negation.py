"""Which "not" of a sentence governs a part of it.

A claim or a quote that is cut out of a sentence can lose the "not" that
reverses it: "did not lower mortality or | improve sleep", "a reduction in
mortality | was not observed". The rules below follow a negation through the
sentence until a clause with its own subject and verb begins. They are
deliberately one-sided: when the reach of a "not" is unclear it counts as
governing, and the claim is reported as not checked instead of getting a
verdict on the opposite statement.
"""

from __future__ import annotations

import re
from typing import List, Tuple

_WINDOW = 600          # characters looked at on either side; a longer clause is not prose

#: Words that reverse a statement.
_REVERSES = re.compile(
    r"\b(?:no|not(?!\s+only\b)|never|neither|nor|none|nobody|nothing|cannot|unable|failed|fails|fail|rarely|hardly|scarcely|barely|seldom|"
    r"infrequently|unlikely|little(?=\s+(?:or\s+no\b|to\b|evidence|effect|support|benefit|difference|change))|"
    r"(?:ineffective|unsuccessful)(?=\s+(?:in|at|for)\b)|(?:is|are|was|were|be|been|proved)\s+(?:\w+ly\s+)?ineffective)\b|"
    r"n['\u2019]t\b|"
    # "Few trials found", but not "a few trials" or "had few side effects".
    r"(?:^|[,;:]|\b(?:that|but|in|across|among|by|whereas|while|although|though)\b)\s*(?:and\s+)?(?:(?:very|only|relatively)\s+)?few\b", re.I)
#: Words that only limit the part they stand in ("adults without diabetes").
_LIMITS = re.compile(r'\b(?:without|lack(?:s|ed|ing)?|absence|absent)\b|\bnon-', re.I)

_AUX = frozenset('is are was were has have had may might could can will would should must did does do'.split())
#: Verbs that are not also used as an adjective.
_PLAIN = frozenset('rose fell grew led showed shows caused causes prevented prevents reduces lowers raises improves increases decreases '
                   'shortens worsens remained remains became leads yields yielded began'.split())
#: Past forms that are also adjectives ("improved sleep"), so they need more proof.
_PAST = frozenset('reduced lowered raised improved increased decreased shortened prolonged worsened declined changed doubled halved '
                  'delayed produced occurred resulted differed received affected extended cut kept had'.split())
_NOT_BEFORE_VERB = frozenset('a an the this that these those of in on at to for from by with without among between during after before under '
                             'over per and or nor as than no not its their his her our any some'.split())
_NOT_SUBJECT = frozenset('also then thus hence so more much even still again less only not never therefore overall generally often '
                         'consequently subsequently instead indeed further very'.split())
_LINKS = frozenset('who whom whose which that when where if whether because since unless until'.split())
_WORDS = re.compile(r"[^\W\d_]+(?:['\u2019-][^\W\d_]+)*['\u2019]?")


def _is_adverb(word: str) -> bool:
    return word in _NOT_SUBJECT or word.endswith('ly')


def _has_clause(text: str, within: int, past_counts: bool) -> bool:
    """*text* begins with, or holds, a subject and its verb."""
    words = [word.lower().replace('\u2019', "'") for word in _WORDS.findall(text[:_WINDOW])][:within]
    for index, word in enumerate(words):
        if word in _LINKS:
            return False                       # what follows depends on another clause
        plain = word[:-3] if word.endswith("n't") else word
        if not (plain in _AUX or word in _PLAIN or past_counts and word in _PAST):
            continue
        if all(_is_adverb(earlier) for earlier in words[:index]):
            continue
        last = words[index - 1]
        if last in _NOT_BEFORE_VERB or last.endswith(("'s", "'")):
            continue
        return True
    return False


def _starts_with_auxiliary(text: str) -> bool:
    """ "and was costly": a second statement about the same subject."""
    words = [word.lower() for word in _WORDS.findall(text[:80])]
    while words and _is_adverb(words[0]) and words[0] not in ('not', 'never'):
        words.pop(0)
    return bool(words) and words[0] in _AUX


# Parts that say nothing about the rest of the sentence.
_ASIDES = (
    re.compile(r'\([^()]*\)'),
    re.compile(r',\s*(?:which|who|whose|although|even\s+though|though|whereas|while|not|rather\s+than|unlike)\b[^,;]*,', re.I),
)
_OPENING = re.compile(r'^\W*(?:although|though|even\s+though|while|whereas|unlike)\b[^,;]*,', re.I)
_JOINT = re.compile(r'(?P<stop>[;:](?=\s))|\b(?P<but>but)\b|\b(?P<contrast>whereas|while|although|though|even\s+though|,\s*yet|and\s+yet)\b|\b(?P<and>and)\b', re.I)
_COMMA_BEFORE = re.compile(r'(?:,|[\])]|[\u00b9\u00b2\u00b3\u2070-\u2079])\s*$')
_EMBEDS = re.compile(r'\b(?:that|whether|if)\b', re.I)


def _piece(text: str, stops: str = ',;') -> str:
    return re.split('[%s]' % stops, text[:_WINDOW], maxsplit=1)[0]


def _ends_reach(sentence: str, low: int, joint: 're.Match[str]') -> bool:
    """A statement of its own begins at *joint*, so a "not" on one side says nothing about the other."""
    left, right = sentence[max(low, joint.start() - _WINDOW):joint.start()], sentence[joint.end():joint.end() + _WINDOW]
    if joint.group('but'):
        return True
    if joint.group('stop') or joint.group('contrast'):
        return _has_clause(_piece(right), 12, True)
    # "and" joins words far more often than statements.
    if not _has_clause(left, 200, True):
        return False                           # "a reduction in mortality and stay | was not observed"
    comma = bool(_COMMA_BEFORE.search(left))
    negation = _REVERSES.search(left)
    embedded = bool(negation and _EMBEDS.search(left, negation.end()))
    if _starts_with_auxiliary(right):
        return not embedded                    # "no trial showed that alpha worked and was safe"
    return _has_clause(_piece(right), 8, comma) and (comma or not embedded)


def _blank(text: str) -> str:
    """Asides replaced by spaces, so that positions stay the same. The commas around them stay."""
    for pattern in _ASIDES:
        text = pattern.sub(lambda match: ',' + ' ' * (len(match.group(0)) - 2) + ',' if match.group(0)[0] == ','
                           else ' ' * len(match.group(0)), text)
    return text


def around(sentence: str, start: int, end: int) -> Tuple[str, str]:
    """The words of the clause before and after ``sentence[start:end]``, without asides."""
    before, after = _blank(sentence[:start]), _blank(sentence[end:])
    plain = before + sentence[start:end] + after
    low, high = 0, len(plain)
    complete = _has_clause(sentence[start:end], 200, True)
    opening = _OPENING.match(plain)
    if opening and opening.end() <= start and _has_clause(_piece(plain[opening.end():]), 12, True):
        low = opening.end()
    for joint in _JOINT.finditer(plain):
        if start < joint.end() and joint.start() < end:
            continue
        if joint.end() <= start:
            if joint.start() >= low and _ends_reach(plain, low, joint):
                low = joint.end()
        elif not complete and (joint.group('but') or joint.group('and') and _starts_with_auxiliary(plain[joint.end():])):
            continue                           # "a reduction | was expected but was not observed": still about the same words
        elif _ends_reach(plain, low, joint):
            high = joint.start()
            break
    return plain[low:start], plain[end:high]


#: "who did not respond": says which people, not what happened.
_WHICH_ONES = re.compile(
    r"\b(?:who|whom|whose|which|that|where|when|if)\s+(?:\w+\s+){0,2}?(?:%s)(?:n['\u2019]t\b|\s+(?:\w+ly\s+)?(?:not|no|never|rarely|seldom)\b)" % '|'.join(sorted(_AUX)), re.I)
#: The sentence takes back what stands before: "... was not observed", "... was seen in no group", "... was rejected".
_TAKEN_BACK = re.compile(
    r"\b(?:%s)\s+(?:(?:\w+ly|also|yet|been|be|seen|found|observed|reported|noted|shown|had|still|however)[\s,]+){0,3}"
    r"(?:not|no|never|neither|nor|none|rarely|hardly|scarcely|barely|seldom|unlikely|absent|refuted|disproved|disproven|ruled\s+out|"
    r"(?<!hypothesis was )rejected|lacking|ineffective|little)\b|"
    r"n['\u2019]t\b|\bcannot\b|\bnever\b|\b(?:failed|fails|fail)\s+to\b|\b(?:rarely|hardly|scarcely|seldom)\b" % '|'.join(sorted(_AUX)), re.I)


_NOT_SEEN = re.compile(r'\bnot\s+(?:been\s+)?(?:observed|seen|found|confirmed|shown|detected|demonstrated|reproduced|significant)\b', re.I)


#: "reduced mortality in no age group": a place, group or time that is none at all.
_IN_NONE = re.compile(
    r'\b(?P<link>in|at|for|with|by|among|across|under|within|during|to|on|of|over|throughout|between|from|after|before|through)\s+'
    r'(?:(?:almost|virtually|practically|nearly|essentially|very|only|relatively)\s+)?'
    r'(?:no(?!\s+(?:more|less|fewer|later|earlier)\b)|none|neither|few|not\s+(?:one|a\s+single|any)|(?:zero|0)(?=\s+(?:out\s+)?of\b))\b', re.I)
#: "compared with no treatment", "in patients with no diabetes": what is compared, or who was studied.
_COMPARED = re.compile(r'\b(?:compared|comparison|relative|contrast|versus|vs\.?|than)\s+$', re.I)
_PEOPLE = re.compile(r'\b(?:patients|adults|children|infants|women|men|people|persons|participants|subjects|individuals|volunteers|those|groups?|arms?)\s+$', re.I)
_DOSE = re.compile(r'\s+(?:[\w-]+\s+){0,2}?(?:doses?|regimens?|agents?)\b', re.I)
#: "with no increase in harm": a second finding next to a complete one.
_NO_CHANGE = re.compile(
    r'\s+(?:[\w-]+\s+){0,3}?(?:increase|decrease|reduction|change|difference|effect|impact|loss|evidence|sign|improvement|benefit|worsening|excess|'
    r'harm|toxicity|complication|event|death|concern|cost|relapse|recurrence)s?'
    r'(?=\s*(?:$|[.,;(\[]|(?:in|on|of|or|and|to|for|from|at|with|between|during|after|was|were)\b))', re.I)
#: "Evidence that ...": the clause is the subject of the sentence. "Adults that smoked ..." is not.
_AS_SUBJECT = re.compile(r'^\W*(?P<head>(?:[\w-]+\s+){0,8}?)(?:that|whether)\s+(?P<next>[\w-]*)', re.I)
#: The verb of a main clause right before "that". "Reports" and "claims" can be nouns and are left out.
_TELLS = re.compile(r'\b(?:\w+ed|found|shown|known|thought|(?:show|suggest|indicate|confirm|demonstrate|conclude|reveal|find|believe|argue|state|note|prove|'
                    r'establishe?|imply|implie)s?)\s*$', re.I)
_SAYS = re.compile(r'\b(?:is|are|was|were|has|have|had|remains?|remained|does|do|did|could|can|cannot|may|might|would|should|will|seems?|seemed|appears?|appeared)\b(?P<what>[^,;]*)', re.I)
_AFFIRMED = re.compile(r'^\s+(?:(?:been|now|also|very|quite|well|[a-z]+ly)\s+)*(?:confirmed|supported|established|demonstrated|shown|proven|proved|replicated|'
                       r'reproduced|accepted|strong|robust|solid|convincing|compelling|consistent|clear|conclusive|abundant|overwhelming)\b', re.I)


#: "..., but not significantly", "..., although the effect was not confirmed", "..., but only in children":
#: a remark on the finding just stated, in a clause of its own.
_CONTRAST = r'\b(?:but|although|though|however|yet|albeit|while|whereas)\b'
_WEAKENED = re.compile(
    _CONTRAST + r"[^.;]{0,60}?(?:\b(?:not|never|no|neither|nor|without|hardly|barely)|n['\u2019]t)\s+(?:[\w-]+\s+){0,3}?"
    r'(?:significan(?:t|ce)|significantly(?=\s*(?:$|[.,;:)]|(?:so|in|at|for|and|when|after|among|compared|different)\b))|'
    r'confirmed|replicated|reproduced|reproducible|robust|convincing\w*|sustained|consistent\w*|reliabl[ey]|conclusive\w*|certain|'
    r'clear\w*|proven|persist\w*|maintained)\b'
    r'|' + _CONTRAST + r'[^.;]{0,60}?\b(?:non-?\s?significan\w*|insignificant\w*|unconfirmed|uncertain|unclear|unproven|inconclusive|disappeared|vanished)\b'
    r'|' + _CONTRAST + r'\s+(?:(?:this|it|the\s+\w+)\s+(?:was|were|is|are)\s+)?(?:seen\s+|found\s+|observed\s+)?only\b', re.I)
_BRACKETED = re.compile(r'[(\[]([^)\]]*)[)\]]')


def _weakened(after: str) -> bool:
    """A remark in brackets or after a "but" takes the finding back or limits it."""
    if _WEAKENED.search(after):
        return True
    return any(_in_none(aside, False) or re.match(r'\s*(?:but\s+)?(?:not\s+(?:statistically\s+)?significant\w*|non-?\s?significant\w*|n\.?\s?s\.?\s*$)', aside, re.I)
               for aside in _BRACKETED.findall(after))


def _in_none(after: str, complete: bool) -> bool:
    for match in _IN_NONE.finditer(after):
        before, rest = after[:match.start()], after[match.end():]
        if _COMPARED.search(before):
            continue
        if match.group('link').lower() == 'with' and _PEOPLE.search(before) and not _DOSE.match(rest):
            continue
        if complete and match.group('link').lower() in ('with', 'at', 'in', 'to') and _NO_CHANGE.match(rest):
            continue
        return True
    return False


def _subject_not_affirmed(sentence: str, start: int, end: int) -> bool:
    """ "Evidence that alpha works | is lacking": unless the sentence clearly affirms the clause, the clause is no finding."""
    before = _blank(sentence[:start])
    opening = _AS_SUBJECT.match(before + sentence[start:end])
    if not opening or opening.start('next') > start or re.search(r'[;,]|\bbut\b', before[opening.start('next'):]):
        return False
    following = opening.group('next').lower()
    if following in _AUX or following in _PLAIN or following in _PAST or following.endswith('ed'):
        return False                           # "Adults that smoked"
    if _has_clause(opening.group('head') + ' x', 12, True) or _TELLS.search(opening.group('head')):
        return False                           # "Trials showed that ..."
    said = _SAYS.search(_WHICH_ONES.sub(' ', _piece(_blank(sentence[end:]), ';')))
    return bool(said) and not _AFFIRMED.match(said.group('what'))


def taken_back(sentence: str, start: int, end: int) -> bool:
    """The rest of the clause negates ``sentence[start:end]``."""
    after = _WHICH_ONES.sub(' ', around(sentence, start, end)[1])
    complete = _has_clause(sentence[start:end], 200, True)
    return bool(_TAKEN_BACK.search(after) or _in_none(after, complete) or not complete and _NOT_SEEN.search(after)
                or _weakened(sentence[end:]) or _subject_not_affirmed(sentence, start, end))


def has_negation(text: str) -> bool:
    return bool(_REVERSES.search(text or '') or _LIMITS.search(text or ''))


def reverses(text: str) -> bool:
    """*text* has a "not", as opposed to a "without"."""
    return bool(_REVERSES.search(text or ''))


def leaves_out_negation(sentence: str, start: int, end: int) -> bool:
    """``sentence[start:end]`` on its own says the reverse of its clause."""
    return has_negation(around(sentence, start, end)[0]) or taken_back(sentence, start, end)


__all__: List[str] = ['around', 'has_negation', 'leaves_out_negation', 'reverses', 'taken_back']
