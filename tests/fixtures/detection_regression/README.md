# Detection regression set

A small, hand-made set of references that are correct, altered or invented. It
answers one question before a release: **did a change make RefChecker miss
something it used to catch, or flag something it used to accept?**

It is a tripwire, not an accuracy figure. The references were chosen by hand,
some because they are hard, so the shares say nothing about real reference
lists. Do not quote them as precision or recall. For accuracy use an
independent labelled set and a validated sample (see
[docs/RESEARCH.md](../../../docs/RESEARCH.md)).

## Files

| File | Content |
|---|---|
| `references.jsonl` | The set, in the `--benchmark` format. `label` is `valid` or `fabricated`, `kind` the group, `work` says what is real: `real` (a well-known public work, cited correctly), `altered` (a real work with false details) or `invented` (no such work). `why` explains a case. |
| `source_answers.jsonl.gz` | What the sources answered when the set was recorded. No key and no address is stored; large fields that no check reads are left out. |
| `pass_marks.json` | The marks, with the date they were measured. |
| `same_authors.json` | Invented works by the cited authors, with an invented record that a source returns. Used by `tests/unit/test_other_work_by_the_same_authors.py`. |

Replaced authors are always Roe, Doe, Stud and the like, and unregistered DOIs
start with 10.5555. Entries with `work: altered` name real authors of classic
papers next to a false detail: they are test cases, not citations.

## In the test suite (offline, no network)

`tests/integration/test_detection_regression_set.py` checks every reference
against the recorded answers, through the same code as a normal check. It
fails when a reference that was caught is missed, when a correct one is
flagged, and also when a known miss is caught now, so that the marks stay
exact. As a table:

```bash
python scripts/detection_regression.py offline
```

When a change alters what is asked, the test says which requests have no
recorded answer. Ask only for those:

```bash
python scripts/detection_regression.py record        # --all records everything again
```

## Before a release (live)

```bash
academic-refchecker --benchmark tests/fixtures/detection_regression/references.jsonl --no-llm \
    --benchmark-group-column kind --benchmark-max-failed-sources 1 --benchmark-output out/detection
python scripts/detection_regression.py check out/detection
```

Use a new output name for every release: an existing one is resumed. The second
command prints one line per rule for the release notes and fails when a live
mark is not met. The live marks leave a little room because indexes change and
sources are down at times. An undecided reference is one that was not found
while more than one source failed; run the first command again to retry those.

## The rules

- `identity`: the work was not found, or the hallucination policy says LIKELY.
- `strict`: any error is reported, "could not verify" included.

A reference with the right work and a wrong journal, year or page is meant to
get a warning or an error, not to be called not found, so `identity` misses the
`wrong_place` group by design.

One failed source is allowed (`max_failed_sources`), because DBLP refuses
scripted requests for hours at a time and did so when the set was recorded.

## What was measured

On 2026-12-30, on the recorded answers, with verification logic
version 20 and without a language model: `identity` flagged 31 of 37 altered or
invented references and none of 36 correct ones; `strict` flagged 34 of 37 and 6
of 36. Live with version 19, while Crossref refused part of the requests, `strict` missed one more
(`bad-place-kaplan`). The live marks allow one miss and one false alarm more. The ids are in
`pass_marks.json`. Known weak points it shows: a group author whose name
contains "and", a title or journal name given in German, and a real article
cited with another journal (`bad-place-crispr`), which goes unremarked when
OpenAlex decides, because OpenAlex's record is not compared by journal.

## Changing a mark

1. Look at every reference that changed, one by one, and find the reason. A
   changed source record is a reason; "the test failed" is not.
2. If the new result is right, edit `pass_marks.json` by hand: only the ids that
   changed, and the date.
3. If it is worse and you accept it, say so in the release notes with the ids.
   Never drop or edit a reference because it fails.
4. New cases are welcome, above all misses that users report. Rebuild them with
   invented names, record their answers, and measure before and after the fix.
