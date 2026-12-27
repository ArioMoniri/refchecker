# Citation check

The citation check asks two questions about a paper:

1. **References.** Does each cited work exist, and is it described correctly?
2. **Claims.** Does the cited work say what the paper says it says?

It points to places worth reading. You decide.

No real language model was run while this feature was built. All automated tests use a stand-in for the model.
No accuracy has been measured, so none is given here. You can measure it on your own labelled claims
(see [Measure it yourself](#measure-it-yourself)).

## References: three tiers

The tiers show the verification result RefChecker already has. No further lookup and no model call is made.

| Tier | Existing result |
|---|---|
| Consistent | verified |
| Minor inconsistency | warning or suggestion |
| Major inconsistency | error, or likely hallucinated |
| Could not check | no match found, a source did not respond, or the check stopped first; the row says which |

"Consistent" is about bibliographic details only. "Could not check" is not evidence that a work does not exist.
When the verifier supplied a correction, the row shows it next to the reference as cited.

A reference whose lookup failed (rather than disagreed) now also shows the "unverified" icon elsewhere in the web app,
so the icon and the tier agree.

## Claims: how it works

1. **Find the citations** (no model). Bracketed numbers, numbers in parentheses, superscripts, alphabetic keys, author-year
   citations and LaTeX `\cite` keys are read. The numbering audit's detector decides the style. If it finds more than one style,
   none, or fewer than three citations, the check says so and links nothing. A citation that matches no entry, or more than one, is
   listed as not matched. It is never attached to the nearest entry. Captions, tables and text after the reference list are not covered.
2. **Split** each cited sentence into short claims, one set per citation. Simple sentences are used as they are. Longer ones are
   split by the model. Code rejects a split that adds a number, unit, comparison sign or negation, or that drops a negation. It asks
   once more, and then reports the claim as not checked. A dropped hedge ("may", "in mice") is flagged.
3. **Read the cited work.** Open-access full text is used when it is available, else the stored abstract. You can supply a PDF.
   Paywalls and access checks are never bypassed. The machine-written one-sentence summary some databases offer is never used as a source.
   - The opening of the text must carry the DOI, arXiv id or title of the reference. Otherwise the claim is not checked.
   - Nothing is fetched for a reference in the tiers "Major inconsistency" or "Could not check", because the text could be from another
     work. Upload the PDF to check it.
4. **Select passages** (no model). Standard BM25 word matching picks up to six passages, plus the best one from the abstract and from the
   results or conclusion. The same source and claim always give the same passages.
5. **Compare.** The model sees one claim and the selected passages, copies the relevant words, and gives a verdict.
6. **Verify the quote** (no model). Every quote is searched for in the passages that were sent. Differences in white space, line-break
   hyphens, ligatures, quotation marks, dashes and letter case are ignored. Digits, decimal points, signs, comparison signs, percent signs
   and "not" must be identical. A quote has at least five words. If any quote is not found, the model is asked once more. If it still
   fails, the quote is discarded and the claim is inconclusive.

### Verdicts

These definitions are given to the model word for word.

| Verdict | Definition |
|---|---|
| Supported | the passages state the whole claim, including direction, size, population and conditions |
| Partly supported | they state part of it, or a weaker or narrower version; the missing part is named |
| Contradicted | they state something that cannot hold together with the claim for the same population, condition and outcome |
| Inconclusive | anything else, including related-topic text and different populations or outcomes |
| Not checked | no judgement was made; the reason is given |

Supported means the cited text states the claim. It does not settle whether the claim holds.

Rules applied by code after the model has answered:

- Supported, partly supported and contradicted need a verified quote of the matching kind.
- "Supported" with a part the passages do not state becomes partly supported.
- A contradiction needs a second reading by the same model. If that does not confirm it, the claim is inconclusive. This catches
  random variation, not an error the model makes twice.
- An abstract, or a text that was cut off, cannot give "contradicted". The claim becomes inconclusive and the quote is still shown.
- If no passage shares a content word with the claim, the claim is inconclusive and no call is made.
- Notes that never change a verdict: a number in the claim is not in the quote; the source cites another work for this; the text carries
  a different identifier; the reference was cited together with others.

## Use it

### Web and desktop app

Open a finished check and choose **Open citation check**. The document is on the left, references and claims on the right. Opening it starts
nothing. The Claims tab counts the cited sentences for free, and you set the limit before any model is called.

- Select a claim to scroll the document to its sentence, or select a mark in the document to open its claim.
- Each verdict has its own shape, word and line style as well as a colour. A sentence with several results shows all of them.
- A sentence that cannot be found exactly in the PDF is reported as not located. No other text is marked in its place.
- **Mark as reviewed** is your own note. It does not change the verdict, other users do not see it, and it lapses when the result changes.
- Keys: `j` and `k` next and previous, `Enter` open, `r` reviewed, `u` next claim not reviewed, `f` filters, `F6` other pane, `Esc` close
  the top layer. Single-key shortcuts can be turned off under **Shortcuts**.
- **Check again** keeps unchanged results. It can also ask the model again for every claim.

### Command line and bulk runs

```bash
academic-refchecker --paper paper.pdf --llm-provider anthropic --check-claims --claims-max 30 --claims-output out/paper
academic-refchecker --paper-list papers.txt --llm-provider openai --check-claims --claims-output out/audit
```

| Option | Meaning |
|---|---|
| `--check-claims` | Run the claim check. Needs `--llm-provider` |
| `--claims-max N` | At most N claims per paper, in document order (default 50, at most 1000) |
| `--claims-max-calls N` | At most N model calls per paper (default 4 per claim) |
| `--claims-max-tokens N` | Stop before N tokens per paper |
| `--claims-max-usd X` | Stop before this estimated cost per paper. Refused when the price of the model is not known |
| `--claims-output PREFIX` | Write `PREFIX.claims.json` and `PREFIX.claims.csv`; for several papers `PREFIX.claims.jsonl` and `PREFIX.claims.csv` |
| `--claims-fulltext REF=FILE` | Use your own PDF for reference number REF (one paper only) |
| `--claims-fulltext-confirmed` | Accept that file even when the title of the reference is not found in it |
| `--claims-no-cache` | Ask the model again |

`refchecker-webui check` takes the same options. With `--json` the audit is under `citation_check`.
Ctrl+C stops after the calls in progress and still writes the finished results.

Papers given as a DOI, PMID or OpenAlex id have a reference list but no paper text, so their claims are not checked.
Batches and research runs started in the web app do not run the claim check by themselves, because it costs model calls. Open it for each paper.

All paths call the same code (`refchecker.claims`). A test runs one paper through the command line, a bulk run and the web API and compares
the results field by field.

## Limits, cost and stored answers

- The claim limit keeps claims in document order. Claims outside it are listed as not checked. A run that stopped early is marked partial.
- Token counts come from the provider. If a provider does not report them they are shown as unknown, never as zero. Cost is an estimate, and it is
  shown only when the price of that exact model is known.
- The number of calls in progress can carry a run slightly past a token or cost limit.
- Temperature 0 is requested. Some models do not accept it; the export says what was sent. Reruns can differ.
- Validated model answers are stored under the cache folder (`claim_support/`), on the command line only with `--cache DIR`. The key covers provider, endpoint, model, temperature, prompt version,
  claim, sentence, source text and kind, passage settings and rule versions. Errors are never stored. Answers based on your uploads are kept apart per user.
- Runs, uploads and review marks are stored with the check and deleted with it.

## Privacy

Sentences from the paper and passages from the sources are sent to the language model provider you configured. With a local model server they stay on
your machine. Logs hold counts and error types, not text.

## What it cannot do

- Figures, tables, supplements and scanned pages may not be read.
- An open-access copy may differ from the published version.
- Only selected passages are judged. A cited work may support a claim in a part that was not read, or in words that share nothing with the claim.
- Full text is cut at 48,000 characters by the current retrieval step. The app says so on each result. An uploaded PDF is read in full.
- Text in languages other than English is untested.
- A quote proves that the words are in the source. It does not prove that they were interpreted correctly.
- The model errs in both directions.
- Text hidden in a source could still sway a verdict, although it cannot get past the quote check.
- Superscript citations that a PDF draws without a smaller or raised font are not recognised.
- No accuracy has been measured. Do not use this check alone for misconduct or acceptance decisions.

## Export

JSON holds the whole audit: versions, provider and model, limits, counts for every state, and for each claim the sentence, place in the paper, reference and
tier, verdict, reason, quotes with their offsets in the source text, source kind and checksum, passages read, notes, and your review mark. CSV has one row per
claim, plus one per citation that was not matched. An empty value means "not recorded". Filters never change an export.

## Measure it yourself

Label claims with one of `supported`, `partly_supported`, `contradicted`, `inconclusive`, then score an audit export or let the model judge them first:

```bash
# labels.csv: id,label,paper_id   (id = claim id in the export)
academic-refchecker --evaluate-claims labels.csv --claims-predictions out/paper.claims.json

# labels.csv: id,label,claim,source_file,paper_id   (source_text works too)
academic-refchecker --evaluate-claims labels.csv --llm-provider anthropic --claims-eval-repeat 3 --claims-eval-output scores.json
```

The result has TP, FP, FN, precision, recall, F1, support and the confusion matrix for each verdict. Recall is given twice: with undecided claims counted as
misses, and with them left out. Precision, recall and coverage have Wilson 95% intervals. F1 is not a proportion, so it gets a seeded bootstrap interval that
resamples whole papers, or none when there are fewer than two. A zero denominator gives "not defined".

Wilson intervals assume independent claims. Claims from one paper are not independent, so read the intervals as too narrow and fill in `paper_id`.
Use two people to label, without showing them the model's verdicts, and keep the claims you tune on apart from the claims you report.
This tool is on the command line only: it works on label files and does not change any check.
