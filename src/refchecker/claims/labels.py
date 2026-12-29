"""Verdict, reason and tier vocabulary of the citation check.

One table for the CLIs, the exports and the web UI (which receives it from the
API), so the same result always reads the same. The wording describes the
passages that were read. It never says whether a claim holds.
"""

from __future__ import annotations

from typing import Any, Dict

# --- verdicts --------------------------------------------------------------

SUPPORTED = 'supported'
PARTLY_SUPPORTED = 'partly_supported'
CONTRADICTED = 'contradicted'
INCONCLUSIVE = 'inconclusive'
NOT_CHECKED = 'not_checked'

#: What the model may answer.
MODEL_VERDICTS = (SUPPORTED, PARTLY_SUPPORTED, CONTRADICTED, INCONCLUSIVE)
#: Every state a claim can be in, in display order.
VERDICTS = (SUPPORTED, PARTLY_SUPPORTED, CONTRADICTED, INCONCLUSIVE, NOT_CHECKED)
#: Verdicts that need a quote found in the source.
EVIDENCE_VERDICTS = (SUPPORTED, PARTLY_SUPPORTED, CONTRADICTED)

VERDICT_LABELS: Dict[str, str] = {
    SUPPORTED: 'Supported',
    PARTLY_SUPPORTED: 'Partly supported',
    CONTRADICTED: 'Contradicted by the passage shown',
    INCONCLUSIVE: 'Inconclusive',
    NOT_CHECKED: 'Not checked',
}

VERDICT_TEXT: Dict[str, str] = {
    SUPPORTED: 'The quoted passage says this.',
    PARTLY_SUPPORTED: 'The quoted passage says part of this, or says it with conditions.',
    CONTRADICTED: 'The quoted passage says something different. Read both before deciding.',
    INCONCLUSIVE: 'The passages that were read do not settle this.',
    NOT_CHECKED: 'No judgement was made for this claim.',
}

#: The definitions given to the model. The documentation repeats them word for word.
VERDICT_DEFINITIONS: Dict[str, str] = {
    SUPPORTED: 'the passages state the whole claim, including direction, size, population and conditions',
    PARTLY_SUPPORTED: 'they state part of it, or a weaker or narrower version; the missing part is named',
    CONTRADICTED: 'they state something that cannot hold together with the claim for the same population, '
                  'condition and outcome',
    INCONCLUSIVE: 'anything else, including related-topic text and different populations or outcomes',
}

# --- reasons ---------------------------------------------------------------

# inconclusive: a judgement was attempted
R_NO_RELEVANT_PASSAGE = 'no_relevant_passage'
R_NOT_ADDRESSED = 'not_addressed_in_passages'
R_ABSTRACT_ONLY = 'abstract_only'
R_TEXT_TRUNCATED = 'text_truncated'
R_QUOTE_NOT_VERIFIED = 'quote_not_verified'
R_NO_QUOTE_GIVEN = 'no_quote_given'
R_CONTRADICTION_NOT_CONFIRMED = 'contradiction_not_confirmed'
R_MIXED_EVIDENCE = 'mixed_evidence'
R_QUOTE_CUTS_NEGATION = 'quote_leaves_out_negation'
R_QUOTE_OTHER_KIND = 'quote_of_other_kind'

# not_checked: no judgement was made
R_NO_SOURCE_TEXT = 'no_source_text'
R_SOURCE_PAYWALLED = 'source_paywalled'
R_SOURCE_REFUSED = 'source_refused'
R_SOURCE_UNREADABLE = 'source_unreadable'
R_SOURCE_TOO_SHORT = 'source_too_short'
R_SOURCE_UNAVAILABLE = 'source_unavailable'
R_SOURCE_IDENTITY = 'source_identity_mismatch'
R_REFERENCE_NOT_CONFIRMED = 'reference_not_confirmed'
R_CLAIM_NOT_FAITHFUL = 'claim_not_faithful'
R_NO_CHECKABLE_CLAIM = 'no_checkable_claim'
R_OVER_LIMIT = 'over_limit'
R_BUDGET = 'budget_reached'
R_CANCELLED = 'cancelled'
R_MODEL_ERROR = 'model_error'
R_MODEL_NO_ANSWER = 'model_no_answer'
R_INVALID_OUTPUT = 'invalid_model_output'
R_RUN_STOPPED = 'run_stopped'

INCONCLUSIVE_REASONS: Dict[str, str] = {
    R_NO_RELEVANT_PASSAGE: 'No passage about this was found in the text that was read.',
    R_NOT_ADDRESSED: 'The passages that were read do not settle this.',
    R_ABSTRACT_ONLY: 'Only the abstract was available, and it does not settle this. Upload the full text to check again.',
    R_TEXT_TRUNCATED: 'Only the first part of the source was read. This may appear later in it. '
                      'Upload the full text to check again.',
    R_QUOTE_NOT_VERIFIED: "The model's quote was not found in the source, so its verdict was discarded.",
    R_NO_QUOTE_GIVEN: 'The model gave no quote for its verdict, so the verdict was discarded.',
    R_CONTRADICTION_NOT_CONFIRMED: 'A second reading did not confirm the first answer.',
    R_MIXED_EVIDENCE: 'The passages that were read point in different directions.',
    R_QUOTE_CUTS_NEGATION: 'The sentence in the source has a "not" that the quote leaves out, so the verdict was discarded. '
                           'Read the whole sentence.',
    R_QUOTE_OTHER_KIND: 'The quote does not fit the verdict the model gave, so the verdict was discarded.',
}

NOT_CHECKED_REASONS: Dict[str, str] = {
    R_NO_SOURCE_TEXT: 'No open-access full text or abstract was found. Upload the full text if you have it.',
    R_SOURCE_PAYWALLED: 'The source is behind a paywall. Upload the full text if you have it.',
    R_SOURCE_REFUSED: 'The source did not allow access. Upload the full text if you have it.',
    R_SOURCE_UNREADABLE: 'No text could be read from the file. It may be a scan. Upload a version with a text layer.',
    R_SOURCE_TOO_SHORT: 'The text that was found is too short to be the full work. Upload the full text if you have it.',
    R_SOURCE_UNAVAILABLE: 'The source did not respond. Try again later, or upload the full text.',
    R_SOURCE_IDENTITY: 'The text that was found does not appear to be the cited work. Upload the full text to check it.',
    R_REFERENCE_NOT_CONFIRMED: 'The reference could not be matched to a published record, so no text was fetched for it. '
                               'Upload the full text to check it.',
    R_CLAIM_NOT_FAITHFUL: 'The sentence could not be split without changing its meaning.',
    R_NO_CHECKABLE_CLAIM: 'The sentence points to this work without a statement to check.',
    R_OVER_LIMIT: 'Outside the claim limit for this run.',
    R_BUDGET: 'The run reached its limit on calls, tokens or cost before this claim.',
    R_CANCELLED: 'The run was stopped before this claim.',
    R_MODEL_ERROR: 'The language model call failed. Try again.',
    R_MODEL_NO_ANSWER: 'The language model gave no answer. Try again.',
    R_INVALID_OUTPUT: 'The language model did not return a usable answer. Try again.',
    R_RUN_STOPPED: 'The run stopped early because of a provider error.',
}

REASON_TEXT: Dict[str, str] = {**INCONCLUSIVE_REASONS, **NOT_CHECKED_REASONS}

#: A few words for a list row.
REASON_SHORT: Dict[str, str] = {
    R_NO_RELEVANT_PASSAGE: 'No passage about this found',
    R_NOT_ADDRESSED: 'Not settled by the passages read',
    R_ABSTRACT_ONLY: 'Only the abstract was read',
    R_TEXT_TRUNCATED: 'Only the first part was read',
    R_QUOTE_NOT_VERIFIED: 'Quote not found in the source',
    R_NO_QUOTE_GIVEN: 'No quote given',
    R_CONTRADICTION_NOT_CONFIRMED: 'Not confirmed by a second reading',
    R_MIXED_EVIDENCE: 'Passages point in different directions',
    R_QUOTE_CUTS_NEGATION: 'Quote leaves out a "not"',
    R_QUOTE_OTHER_KIND: 'Quote does not fit the verdict',
    R_NO_SOURCE_TEXT: 'No open text found. Upload the full text',
    R_SOURCE_PAYWALLED: 'Behind a paywall. Upload the full text',
    R_SOURCE_REFUSED: 'Access not allowed. Upload the full text',
    R_SOURCE_UNREADABLE: 'File has no readable text',
    R_SOURCE_TOO_SHORT: 'Text too short. Upload the full text',
    R_SOURCE_UNAVAILABLE: 'Source did not respond',
    R_SOURCE_IDENTITY: 'Text found may be another work',
    R_REFERENCE_NOT_CONFIRMED: 'Reference not matched. Upload the full text',
    R_CLAIM_NOT_FAITHFUL: 'Sentence could not be split safely',
    R_NO_CHECKABLE_CLAIM: 'No statement to check',
    R_OVER_LIMIT: 'Outside the claim limit',
    R_BUDGET: 'Limit reached first',
    R_CANCELLED: 'Stopped first',
    R_MODEL_ERROR: 'The model call failed',
    R_MODEL_NO_ANSWER: 'The model gave no answer',
    R_INVALID_OUTPUT: 'The model answer was not usable',
    R_RUN_STOPPED: 'The run stopped first',
}

#: Failures that a second attempt can put right. A run that has any is not complete.
MODEL_FAILURES = (R_MODEL_ERROR, R_MODEL_NO_ANSWER, R_INVALID_OUTPUT)
#: Reasons that end when the user supplies the text.
NEEDS_TEXT = (R_REFERENCE_NOT_CONFIRMED, R_NO_SOURCE_TEXT, R_SOURCE_PAYWALLED, R_SOURCE_REFUSED, R_SOURCE_UNREADABLE,
              R_SOURCE_TOO_SHORT, R_SOURCE_IDENTITY)

# --- flags -----------------------------------------------------------------

FLAG_TEXT: Dict[str, str] = {
    'number_not_in_quote': 'Number not found in the quote; check the unit or rounding.',
    'secondary_citation': 'The source cites another work for this.',
    'truncated_source': 'Only the first part of the source was read.',
    'different_version': 'The text that was read carries a different identifier from the one cited.',
    'grouped_citation': 'Cited together with other works. Each may cover only part of the sentence.',
    'not_split': 'The whole sentence, or the part before the citation, was checked as one claim.',
    'hedge_dropped': 'The sentence is more cautious than the claim that was checked.',
    'missing_part_not_named': 'The model did not say which part is missing.',
    'identity_confirmed_by_user': 'You confirmed that the uploaded file is the cited work.',
    'language_mismatch': 'The source may be in another language.',
    'contradicting_evidence': 'One of the quotes points against the claim.',
    'no_shared_words': 'The quote shares no words with the claim. Check that it is about the same thing.',
    'negation_outside_quote': 'The sentence in the source has a "not" outside the quote. Read the whole sentence.',
    'negation_outside_claim': 'The sentence in the paper has a "not" that this claim leaves out. Read both.',
    'earlier_result_kept': 'This result could not be renewed in the last run. It is the earlier one.',
}

#: Notes that belong next to the verdict in a list or a terminal.
LISTED_FLAGS: Dict[str, str] = {
    'number_not_in_quote': 'Number not in the quote',
    'contradicting_evidence': 'One quote points against the claim',
    'no_shared_words': 'Quote shares no words with the claim',
    'negation_outside_quote': 'A "not" outside the quote',
    'negation_outside_claim': 'A "not" left out of the claim',
    'different_version': 'Different identifier',
    'secondary_citation': 'Source cites another work',
    'hedge_dropped': 'Less cautious than the sentence',
    'earlier_result_kept': 'Earlier result',
}

#: What the model said a quote does.
ROLE_LABELS: Dict[str, str] = {
    'supports': 'Supports the claim',
    'contradicts': 'Points against the claim',
    'qualifies': 'Adds a condition or limit',
}

# --- reference tiers -------------------------------------------------------

TIER_CONSISTENT = 'consistent'
TIER_MINOR = 'minor'
TIER_MAJOR = 'major'
TIER_COULD_NOT_CHECK = 'could_not_check'
TIERS = (TIER_CONSISTENT, TIER_MINOR, TIER_MAJOR, TIER_COULD_NOT_CHECK)

TIER_LABELS: Dict[str, str] = {
    TIER_CONSISTENT: 'Consistent',
    TIER_MINOR: 'Minor inconsistency',
    TIER_MAJOR: 'Major inconsistency',
    TIER_COULD_NOT_CHECK: 'Could not check',
}

TIER_REASONS: Dict[str, str] = {
    'no_match': 'Not found in the sources that answered.',
    'no_match_some_failed': 'Not found in the sources that answered. At least one source did not answer, so this is not settled.',
    'not_a_public_work': 'Not a public work, so no source was searched.',
    'unparsed_reference': 'The title of this citation could not be read, so it could not be looked up.',
    'source_failed': 'A source did not respond, so this is not settled. Try again later.',
    'not_finished': 'The check stopped before this reference.',
    'incomplete_result': 'The stored result is incomplete. Check the reference again.',
}

# --- sources ---------------------------------------------------------------

BASIS_FULL = 'full_text'
BASIS_TRUNCATED = 'truncated_full_text'
BASIS_ABSTRACT = 'abstract_only'
BASIS_UPLOAD = 'user_upload'

BASIS_LABELS: Dict[str, str] = {
    BASIS_FULL: 'Full text',
    BASIS_TRUNCATED: 'First part of the full text',
    BASIS_ABSTRACT: 'Abstract only',
    BASIS_UPLOAD: 'File you uploaded',
}

# --- fixed notices ---------------------------------------------------------

HELP_SUPPORT = 'Supported means the cited text states the claim. It does not settle whether the claim holds.'
NOTICE_MODEL = ('A language model made these judgements and can err in both directions. '
                'Read the quoted passage before you act on one.')
NOTICE_SHORT = 'Judged by a language model, which can err. Read the quote first.'
NUMBERING_NOTICE = ('Citation numbers were matched by position, because they could not be compared with the printed reference list. '
                    'Check that the first few claims point to the right reference.')
LOWER_BOUND_NOTICE = ('Some sentences were not split into claims. Each is counted once per cited reference, so the real number of claims can be higher.')
LIMITS = (
    'Only selected passages of the text that could be read were judged. Figures, tables, supplements and scanned '
    'pages may not have been read, and an open-access copy can differ from the published version. A quote proves that '
    'the words are in the source, not that they were interpreted correctly. No accuracy has been measured for this '
    'check. Do not use it alone for misconduct or acceptance decisions.'
)

UNRESOLVED_TEXT: Dict[str, str] = {
    'no_entry': 'The citation does not match an entry in the reference list.',
    'ambiguous': 'The citation matches more than one entry in the reference list.',
    'bad_range': 'The citation range could not be read.',
}

ABSTAIN_TEXT: Dict[str, str] = {
    'no_text': 'This check has a reference list but no paper text. Check the full paper to compare claims.',
    'no_references': 'No references were read from this paper, so there is nothing to compare.',
    'no_citations': 'No in-text citations were found, so there are no claims to check.',
    'too_few': 'Fewer than three in-text citations were found, too few to tell the citation style.',
    'mixed': 'More than one citation style was found, so citations could not be linked to references reliably.',
    'list_mismatch': 'Most in-text citations do not match the reference list that was read, so none were linked.',
}


def vocabulary() -> Dict[str, Any]:
    """Everything a client needs to print a run in the same words."""
    return {
        'verdicts': [{'key': key, 'label': VERDICT_LABELS[key], 'text': VERDICT_TEXT[key]} for key in VERDICTS],
        'reasons': dict(REASON_TEXT),
        'reasons_short': dict(REASON_SHORT),
        'needs_text': list(NEEDS_TEXT),
        'model_failures': list(MODEL_FAILURES),
        'flags': dict(FLAG_TEXT),
        'listed_flags': dict(LISTED_FLAGS),
        'roles': dict(ROLE_LABELS),
        'tiers': [{'key': key, 'label': TIER_LABELS[key]} for key in TIERS],
        'tier_reasons': dict(TIER_REASONS),
        'bases': dict(BASIS_LABELS),
        'unresolved': dict(UNRESOLVED_TEXT),
        'abstain': dict(ABSTAIN_TEXT),
        'help_support': HELP_SUPPORT,
        'notice': NOTICE_MODEL,
        'notice_short': NOTICE_SHORT,
        'lower_bound': LOWER_BOUND_NOTICE,
        'limits': LIMITS,
    }
