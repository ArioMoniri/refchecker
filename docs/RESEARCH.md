# Auditing a corpus for fabricated references

This guide covers running RefChecker over hundreds or thousands of papers to
estimate how many references do not correspond to a real work. It describes
the workflow, the output schema, and the limits of what the numbers mean.

Everything here runs through the same bulk pipeline and verification core as
`--paper-list` has always used. Research mode adds identifier inputs,
structured reference sources, a per-reference export and a validation
workflow around it.

> **A flag is a candidate, not a finding.** The tool reports references it
> could not match. Whether a reference is fabricated is decided by people in
> the validation step, and the published number should be the validated one.

## Contents

- [Quick start](#quick-start)
- [1. Build the paper list](#1-build-the-paper-list)
- [2. Run the audit](#2-run-the-audit)
- [3. Read the outputs](#3-read-the-outputs)
- [4. Validate by hand](#4-validate-by-hand)
- [5. Report](#5-report)
- [Output schema](#output-schema)
- [Exit codes](#exit-codes)
- [Caveats](#caveats)
- [Replicating published designs](#replicating-published-designs)
- [Path parity](#path-parity)
- [In the web UI and desktop app](#in-the-web-ui-and-desktop-app)

## Quick start

```bash
export REFCHECKER_CONTACT_EMAIL=you@university.edu   # polite pools (Crossref, OpenAlex, NCBI)
```

```bash
academic-refchecker --paper-list corpus.csv --no-llm \
  --research-export out/audit --validation-sample 200 --seed 1
```

That writes `out/audit.references.csv` (one row per reference),
`out/audit.papers.csv`, `out/audit.summary.json`, `out/audit.manifest.json`
and a blinded rating sheet. If the run is interrupted, run the same command
again; it continues where it stopped.

## 1. Build the paper list

`--paper-list` takes a text file with one paper per line, or a CSV/TSV.
Lines can mix identifier types:

| Line | Treated as |
|---|---|
| `2301.00001`, `arxiv:2301.00001`, `https://arxiv.org/abs/2301.00001` | arXiv paper |
| `10.1371/journal.pone.0230416`, `doi:…`, `https://doi.org/…` | DOI |
| `PMC7029158`, `pmcid:PMC7029158`, a PMC article URL | PubMed Central id |
| `pmid:32046819`, `32046819` (5–9 digits), a PubMed URL | PubMed id |
| `W2741809807`, `openalex:W…`, an OpenAlex work URL | OpenAlex work |
| `paper.pdf`, `refs.bib`, `main.bbl`, `main.tex`, `refs.txt` | local file |
| `corpus/`, `corpus/**/*.pdf` | every supported file in the directory or glob |
| `https://…/paper.pdf`, an OpenReview URL | remote PDF |

A line the tool cannot classify is kept and reported as a failed paper, so the
denominator is never silently reduced. arXiv DOIs (`10.48550/arXiv.…`) are
treated as arXiv papers. A prefix (`doi:`, `pmid:`, `pmcid:`, `openalex:`,
`arxiv:`) always wins over guessing.

In a CSV the identifier comes from the first column named `id`, `paper`,
`paper_id`, `spec`, `identifier`, `doi`, `pmcid`, `pmid`, `arxiv_id`, `arxiv`,
`openalex_id`, `url`, `path` or `file`. Other columns are kept as strata.
Columns named `venue` and `year` feed the per-venue/year summary; every extra
column appears in the export as `stratum_<column>`.

```csv
doi,venue,year
10.1371/journal.pone.0230416,PLOS ONE,2020
10.1145/3292500.3330701,KDD,2019
```

### Your own reference lists

When you have the reference lists already (from a publisher's page, a citation
index or your own transcription), put them in the paper list: a `.csv` or
`.tsv` with one row per **citation** and a `citation` column. Nothing is then
fetched for the citing article, and every citation is checked like any other.

```csv
doi,position,citation,citation_doi,citation_pmid,source,retrieved,venue,year
10.5555/example.1,1,"Roe J, Doe A. An invented example. J Example Stud. 2019;4(2):11-19.",,,Publisher page,2026-01-31,J Example Med,2024
10.5555/example.1,2,"Doe A. A second invented example. J Example Stud. 2020;5(1):3-9.",10.5555/jes.2020.3,,Publisher page,2026-01-31,J Example Med,2024
10.5555/example.2,1,"Stud E. A third invented example. Example Lett. 2018;2:41-44.",,,Citation index export,2026-02-02,Example Lett,2023
```

| Column | | Content |
|---|---|---|
| `doi` (or `pmid`, `pmcid`, `openalex_id`, `arxiv_id`, `id`) | required | The **citing** article, on every row. |
| `citation` | required column | The citation as printed, in double quotes when it contains a comma. A cell may be empty when the row has a `citation_doi` or `citation_pmid`. |
| `source` | required | Where the list comes from, in your words. The same on all rows of an article. |
| `retrieved` | required | The day you took it from there, as `2026-01-31`. The same on all rows of an article. |
| `position` | optional | The number of the citation in the list, from 1 without gaps. Without the column the order of the rows counts. |
| `citation_doi`, `citation_pmid` | optional | Identifiers of the **cited** work. A PMID is used only when its record agrees with the citation text. |
| any other | optional | Describes the citing article (`venue`, `year`, `title`, your own strata), as in any paper list. The same on all rows of an article. |

```bash
academic-refchecker --paper-list lists.csv --no-llm --research-export out/audit
academic-refchecker --paper one_article.csv --no-llm
```

`--paper` takes a file with the list of one article. In the web UI, upload the
file under **Bulk → Research export**. A file with mistakes is not started; the
message names each line and column, for example
`line 7, retrieved: "31.1.2026" is not a date like 2026-01-31`.

The export gives `extraction_method` `supplied_list`, and `list_source` and
`list_retrieved` on every reference and paper. A DOI from `citation_doi` that
the citation text does not contain has `ref_doi_source` `supplied`. The
manifest lists the origins with their dates and counts and a hash of all lists
(`supplied_reference_lists`). The citation text is parsed as described under
[Deterministic mode](#deterministic-mode), or by the language model when one is
set. When you edit a list and resume the run, the articles that changed are
checked again in full.

### Sampling

```bash
academic-refchecker --paper-list corpus.csv --sample 500 --sample-stratify-by venue --seed 1 \
  --no-llm --research-export out/audit
```

`--sample N` draws N papers with a seeded generator, so the same seed and list
give the same sample. With `--sample-stratify-by COLUMN` the sample is
allocated proportionally across the values of that CSV column, with at least
one paper per stratum when N allows. The list hash and the seed are recorded
in the manifest.

## 2. Run the audit

### Where the reference list comes from

For DOI, PMID, PMCID and OpenAlex inputs the tool reads a structured reference
list instead of parsing a PDF. Each paper records which one it used in
`extraction_method`:

| `extraction_method` | Source | Notes |
|---|---|---|
| `pmc_jats` | PubMed Central full-text XML | Tagged fields per reference. References the publisher supplied as untagged text are parsed from the citation string (`extraction_confidence` `low` without an LLM). |
| `crossref_deposited` | References the publisher deposited with Crossref | Often only the first author, so author errors from this source concern the first author only. Some publishers (Elsevier among them) often deposit no article title: such a reference is verified by its DOI alone, with no title check, and is never searched by author and journal. Some publishers deposit one unparsed string per reference (parsed the same way), or nothing. |
| `pubmed_reference_list` | The reference list of the article's PubMed record (`ReferenceList`) | **Opt-in** (`pubmed`). Citation strings with the DOI, PMID and PMCID NLM matched to them, also for articles whose XML PMC withholds. Entries without ids are kept. Many articles have no list, and a list can be partial. `ref_doi_source` is `pubmed`: the authors did not write these ids. |
| `supplied_list` | Your own list in the paper list | See [Your own reference lists](#your-own-reference-lists). |
| `openalex_referenced_works` | OpenAlex outgoing citations | **Opt-in.** Lists only references OpenAlex resolved to a real work, so a fabricated reference cannot appear. Not usable for fabrication rates. |
| `latex_source_bbl`, `latex_source_bib`, `latex_file`, `bibtex_file`, `text_file` | arXiv source (compiled `.bbl` or `.bib`) or local files | Author-supplied fields. |
| `pdf_llm`, `pdf_grobid`, `pdf_text_regex`, `pdf_text_heuristic` | PDF text | Subject to extraction errors; see [Caveats](#caveats). `pdf_text_heuristic` is the deterministic parser used when neither an LLM nor GROBID is available, and is the least reliable. |

`--structured-sources` chooses the sources and their order: they are tried
in the order given, and the first with a reference list is used. For example,
`crossref,jats` uses a Crossref deposit when there is one and PMC only
otherwise. The default is `jats,crossref`. `all` means
`jats,crossref,pubmed,openalex`, and `none` refuses identifier inputs that have no
PDF. When `pubmed` is listed but another source is used, `extraction_notes`
gives both reference counts if they differ; the lists are never merged, and
equal counts do not prove a list complete. Before v3.4.17 the order given was ignored: JATS was always tried first.

A paper with no reference list in any enabled source is recorded as
`extraction_failed` with `failure_reason` starting
`no_structured_references:`. When the item's metadata says it is a kind that
normally has no reference list (Crossref or OpenAlex type `erratum`,
`paratext`, `retraction`, `supplementary-materials`, `peer-review` or
`component`, from either source even when the other calls it an article; a
title that starts `Erratum`, `Corrigendum`, `Correction:` or `Correction to`,
or is just `Correction`; a single printed page such as `112-112` or `2051-2051.e1`; a
supplement page or two-page supplement range such as `S12` or `S90-S91`, as
for meeting abstracts; or front-matter pages such as `A4-A8`), the reason
starts `no_references_expected:` instead. A lone number or `e45` (usually an
article number), an abbreviated range such as `1123-45`, and longer `S`
ranges (full supplement articles) are not counted. A source that
could not be reached gives status
`failed` and a reason starting `source_unavailable:` that names the host and
what failed (for example `api.crossref.org: HTTP 503 after 6 attempt(s)` or
`timeout (ReadTimeout)`). If every failed attempt was an HTTP 429, the reason
starts `rate_limited:` instead, so throttling can be told apart from an
outage. Before giving up, each structured-source request is
tried up to 6 times (`REFCHECKER_SOURCE_MAX_ATTEMPTS`), waiting as the
server's `Retry-After` asks (up to 5 minutes, for every request to that host)
or with jittered exponential back-off from 2 s. A paper that is still refused is
asked for once more when the other papers are done, at least a minute later. The
end of the run names the papers that failed even then, the summary counts them
(`papers_source_unavailable`), and `--retry-failed transient` picks them up. These are different situations and are reported separately. `extraction_failed` is the same
status the ordinary reports (`--report-file`) use for a paper whose
bibliography could not be extracted.

### Deterministic mode

`--no-llm` guarantees that no LLM is called: no LLM extraction, no LLM
hallucination review, no web search. Two runs over the same inputs then differ
only where the bibliographic APIs answer differently. The manifest records
`deterministic_no_llm: true`.

In this mode:

- arXiv papers are read from their LaTeX source (`.bbl` or `.bib`), which
  needs no LLM.
- PDFs without a GROBID server are parsed with deterministic heuristics
  (`pdf_text_heuristic`). A paper where that finds nothing usable is
  `extraction_failed` rather than reported as having zero references.
- Untagged citation strings from JATS or Crossref are parsed with the same
  deterministic parser and then verified like any other reference. They are
  marked `extraction_confidence` `low`. Identifiers the source supplied (DOI,
  URL) are kept. A string the parser cannot split into fields is exported as
  `not_checked` with the info code `unparsed_reference`.
- Some lists lost the marks between the fields ("Doe J A.Title J Example Med
  201525(3):123-130"). The parser puts them back: the title ends where a journal
  of the NLM catalogue, or a name that starts with "J", begins. When neither is
  found the title stays empty. In 788 PubMed articles (December 2026) this and
  related fixes gave 418 of 482 changed citations the title PubMed has, 40
  before; 3 were read worse.
- The end of a run says how many references were never looked up, with a warning
  from 3%.

Treat `low` rows with care: a mis-split title will not be found in any
database and looks like a fabricated reference. The summary counts them
(`references_low_extraction_confidence`, and
`flagged_with_low_extraction_confidence` among the flags) so that rates can
be reported with and without them.

Without `--no-llm`, an LLM provider (`--llm-provider`) parses those strings
and the hallucination review runs as in a normal check. The manifest then
records the model ids and token usage.

### Not found, or could not check

Each reference gets one of six outcomes:

| `outcome` | Meaning |
|---|---|
| `verified` | A source returned a matching record. Metadata disagreements are in `error_codes`. |
| `not_found` | Every source that was asked answered, and none had the work. |
| `not_indexed_expected` | As `not_found`, but the citation has a feature of works these sources often do not hold. Still flagged. See [REFERENCE-KINDS.md](REFERENCE-KINDS.md). |
| `not_a_public_work` | The citation describes something never published. Not searched, not flagged. |
| `indeterminate` | No match, and at least one source could not answer (rate limit, timeout, outage). |
| `not_checked` | Not sent for verification: an unparsed citation string, or a reference the checker skips. |

For every reference, each source's answer is recorded in `source_answers`
with one of these states:

| State | Meaning | Counts as |
|---|---|---|
| `matched` | Returned the record that was accepted. | — |
| `found` | Returned a record, but another source's record was used. | — |
| `negative` | Was called and gave a valid answer without a match. | evidence of absence |
| `failed(reason)` | Was called and could not answer. `reason` is, for example, `rate_limited`, `timeout`, `server_error`, `error`, or `non_json_response` (DBLP sent a web page, such as a bot-check page, instead of JSON). | could not check |
| `not_applicable(reason)` | Cannot hold this reference, so was not called: DataCite without a DOI (`no_doi`), a proceedings index for another venue (`no_known_program`), a source that needs a title (`no_title`), DBLP for a reference that is clearly outside computing (`non_cs_venue`: a biomedical or clinical work, not an arXiv preprint, with no computing word in its title or venue). | neither |
| `skipped(reason)` | Not called for another reason: the local database already answered for it (`local_s2_answered`), its search cannot be used (`search_results_rendered_client_side` for ACL Anthology, whose search page is built in the browser), Semantic Scholar was paused after a 429 and another source verified the reference (`rate_limit_pause`, see [Semantic Scholar pacing](#semantic-scholar-pacing)), or PubMed's record agrees with the citation in every field (`confirmed_by_pubmed`, see [References without a DOI](#references-without-a-doi)). | neither |

From these:

- `sources_queried` lists the sources that were called (`matched`, `found`,
  `negative` or `failed`).
- `sources_failed` lists the `failed` ones with their reason. Errors,
  timeouts and throttling are failures for every source, including DBLP, ACL
  Anthology, DataCite and the proceedings and report indexes.
- `n_sources_negative` counts the `negative` ones. It is never larger than
  the number of sources called minus the number that failed.
- `n_sources_negative_counted` counts the `negative` ones that the
  `not_found` rule uses (see `--not-found-sources` below).

A failed lookup is never counted as evidence that a work does not exist, and
a source that was not asked is never counted as having said no.

By default the rule is strict: an unmatched reference is `not_found` only when
at least one source answered `negative` and none `failed`; one failed source
makes it `indeterminate`. `--not-found-min-sources K` relaxes it, so a
reference is `not_found` once at least K sources answered `negative` even if
others failed.

`--not-found-sources LIST` (comma-separated source names, for example
`crossref,openalex,pubmed,semantic_scholar`) restricts which negative
answers count toward K. It needs `--not-found-min-sources K` with K > 0
because the strict rule does not count sources. Names are those in
`source_answers`: `semantic_scholar`, `crossref`, `openalex`, `pubmed`,
`dblp`, `acl_anthology`, `openreview`, `arxiv_citation`,
`official_proceedings`, `institutional_reports`, `datacite`, `paperclip` and
`europe_pmc`, `open_library` (only when turned on), and
the local snapshots `local_s2`, `local_openalex`, `local_crossref`,
`local_dblp`, `local_acl` (aliases: `s2`, `arxiv`, `acl`, `medline`, `ncbi`).

Use it when the corpus is outside computer science. DBLP, ACL Anthology,
OpenReview and the proceedings indexes only hold computer-science and
computational-linguistics venues, so their negative answer is weak evidence
for a biomedical or clinical work: with `--not-found-min-sources 2`, two
such negatives would otherwise be enough to call a clinical article
`not_found`. The rule in force, the source list and the domain-limited
sources are written to the manifest (`thresholds.not_found_rule`,
`thresholds.not_found_sources`, `thresholds.domain_limited_sources`).

### Sources

`--extra-sources LIST` (also a field of the research form, and Settings >
General for ordinary checks) asks `europe_pmc` and `open_library` as well,
after the standard sources found no match. Both are off by default. Europe PMC
holds PubMed's records, so the two are not independent evidence, and Open
Library holds books only. Their negative answers are recorded, but count
toward `--not-found-min-sources` only when `--not-found-sources` names them.
See [REFERENCE-KINDS.md](REFERENCE-KINDS.md#optional-sources) for terms, limits
and the sources left out.

Each reference is checked against the shared verification core's sources:
Semantic Scholar, Crossref, OpenAlex, DBLP, ACL Anthology, OpenReview, arXiv,
DataCite, official proceedings and report indexes, and PubMed.

PubMed is queried through NCBI E-utilities (ESearch by title words, first
author surname and year, then by title alone, followed by ESummary). It is
asked alongside Crossref and OpenAlex when a reference looks biomedical
(a medical journal name or clinical words in the title, or a PMID/PMCID), and
as a last resort for other unmatched references. It finds MEDLINE articles
that have no DOI or that the other indexes miss, mostly older clinical
literature. Its requests share the NCBI rate limit with the structured
sources (3 per second, 10 with `NCBI_API_KEY`), carry the contact e-mail,
and are retried before being recorded as `failed`.

Journal names are compared through NLM's journal catalogue (`J_Medline.txt`,
about 38,000 journals, shipped with the package as
`refchecker/data/nlm_journals.tsv.gz`; rebuild it with
`scripts/build_nlm_journals.py --download`). A cited title, MEDLINE
abbreviation or ISO abbreviation that names the same catalogue journal as the
matched record's venue is not a venue mismatch: `BMJ` / `BMJ (Clinical
research ed.)`, `Lancet` / `The Lancet`, `N Engl J Med` / `The New England
journal of medicine`. Different journals, such as `JAMA` and `JAMA Surgery`,
stay different. This is verification logic version 14.

A reference is `flagged` when the outcome is `not_found`, or when the shared
hallucination policy returned LIKELY. `indeterminate` and `not_checked`
references are never flagged. `flag_basis` says which rule applied.

### Rate limits and keys

| Option or variable | Effect |
|---|---|
| `--contact-email` / `REFCHECKER_CONTACT_EMAIL` | Sent to Crossref, OpenAlex and NCBI for their polite pools. |
| `--ncbi-api-key` / `NCBI_API_KEY` | Raises the NCBI E-utilities limit from 3 to 10 requests per second. |
| `--semantic-scholar-api-key` / `SEMANTIC_SCHOLAR_API_KEY` | Strongly recommended. Without it Semantic Scholar throttles quickly and many references end up `indeterminate`. |
| `--s2-rps N` / `REFCHECKER_S2_RPS` | Semantic Scholar requests per second for the whole process (all threads and the batch prefetch share it). Default 1.0 with an API key, 0.5 without. |
| `--s2-max-attempts N` / `REFCHECKER_S2_MAX_ATTEMPTS` | Attempts per Semantic Scholar request (default 6). |
| `OPENALEX_API_KEY` | Sent to OpenAlex when set. |
| `--database-dir`, `--s2-db`, `--openalex-db`, `--crossref-db`, `--dblp-db` | Local database snapshots. The most reliable way to avoid `indeterminate` at scale. |

Requests to each structured source are spaced per host, and per-API limits in
the verification core apply as in any other run.

#### Semantic Scholar pacing

Semantic Scholar requests are paced by one limiter shared by every worker
thread. A 429, a 5xx answer or a timeout is retried: the wait is the
server's `Retry-After` when it sends one (capped at 60 s), otherwise an
exponential back-off with jitter (about 1, 2, 4 ... s). A 429 pauses every
Semantic Scholar request, not only the one that got it, and a request that
was already waiting for its turn when the pause began waits for the end of
the pause too. Only a request that still fails after `--s2-max-attempts` is
recorded as `semantic_scholar:failed(rate_limited)` (or `server_error`,
`timeout`). The rate in force is in the manifest
(`config.semantic_scholar_rate`).

The pause holds back Semantic Scholar only. Requests to Crossref, OpenAlex,
PubMed, arXiv and the other sources never wait for it, and a worker thread
does not sleep in it while another source could answer for its reference:

- While Semantic Scholar is paused, and right after a lookup gets a 429,
  the reference is checked against the other sources first. If one of them
  verifies it, Semantic Scholar is recorded as
  `semantic_scholar:skipped(rate_limit_pause)`: not called, so not
  `failed` and not counted in `n_sources_negative`.
- If no other source verifies it, Semantic Scholar is asked again and the
  lookup waits out the pause and retries as above, so a reference that only
  Semantic Scholar can decide is never given up because of a pause.
- Semantic Scholar lookups that would only add to a reference that is
  already verified are not sent during a pause: the link to the Semantic
  Scholar record of an arXiv preprint that arXiv verified, the top-up of a
  sparse Semantic Scholar record (abstract, TL;DR, citation counts), and the
  display enrichment of the app and CLI reports. Outside a pause they run as
  before. No research export column comes from them.

Outside a pause the order of the sources is unchanged. During one, a
reference that Semantic Scholar and another source both hold can be
decided by the other source's record (verification logic version 13).
Lowering `--s2-rps` does not prevent 429s on its own; this is what keeps a
few 429s from stalling every worker in a large research audit.

#### References without a DOI

A reference without a DOI is searched by title, one request per source and
reference, and Semantic Scholar's rate then sets the pace of a long list. For
a list, RefChecker first sends the journal, year, volume, first page and first
author of all such references to PubMed's citation matcher
([ECitMatch](https://www.ncbi.nlm.nih.gov/books/NBK25499/)), 50 per request.

PubMed's record is accepted only when the title, all authors, the journal,
year, volume and first page agree with the citation. The other sources are
then recorded as `skipped(confirmed_by_pubmed)`: not asked, and not a negative
answer. With any difference, with no match, and when PubMed does not answer,
the reference is searched in all sources in the usual order, so a reference is
only `not_found` after the same sources as before.

Measured in December 2026 on 98 public references without a DOI (half drawn
from PubMed, half from Crossref) and 17 altered copies, one live run each: 59
needed no other source, requests to Crossref fell from 165 to 73 and to
Semantic Scholar from 172 to 136 (it was often rate limited), and the time
from 533 to 342 seconds. No reference that was verified became unverified, and
no altered one was cleared. Four venue or year warnings disappeared, each
caused by a Semantic Scholar record that differs from PubMed's. A list outside
medicine gains little.

#### DBLP

DBLP sometimes answers automated clients with a bot-check web page instead
of JSON. That answer is `dblp:failed(non_json_response)`; after three in a
row DBLP is not called for ten minutes, and those references are recorded
the same way. Request counts per source are
recorded in the manifest.

### Resuming

Run the same command again after a stop, a crash or a kill. Finished papers
(`PREFIX.checkpoint.jsonl`) are skipped. Unfinished papers go on where they
were: every reference is saved in `PREFIX.partial.jsonl` as soon as it is
looked up, so only the references being looked up at that moment are looked up
again (with the defaults at most 36: 6 papers with `--max-workers` 6 each). The files of a resumed run are the same as those of a run that was
never stopped, apart from times and the order in which sources answered. A row
keeps the time of its lookup (`checked_at`).

A saved reference is used only when nothing that could change its result has
changed: the reference list of the paper, the verification logic version, the
model, the sources, the rule for "not found" and the local databases.
Otherwise it is looked up again, and the run says how many were. Options for speed
and output (`--max-workers`, `--s2-rps`, `--s2-max-attempts`, `--report-file`)
and the choice of papers can change. Papers that are finished keep their rows
whatever changed; use a new PREFIX to check them again.

The reference list itself is fetched or read again on resume. When a language
model reads it from a PDF, add `--cache DIR`: a model can give a slightly
different list the second time, and then the paper starts again.

`PREFIX.partial.jsonl` is deleted when the run is complete. Lists checked with
`--report-file` and no `--research-export` resume in the same way.

### Stopping a run

| How | What happens | Exit code |
|---|---|---|
| `--max-runtime 2h` | No new reference is started once the time is up, counted from the start of the command. References being looked up get up to 8 seconds, then everything is saved. | 4 |
| SIGTERM (`kill`, a batch system, `docker stop`) | The same. | 4 |
| A second SIGTERM, or Ctrl-C | The run ends at once. References already looked up are saved. | 130 |
| SIGKILL, power loss | The same command resumes all the same. | none |

The tables and the summary are then written for the papers finished so far,
which can take some seconds for a large export, so set `--max-runtime` a few
minutes below the limit of the machine. `TIME` is written as `2h`, `90m`,
`1h30m` or `45s`; a plain number is minutes. To run until a list is done on a
machine that limits job time, start the same command while it returns 4:

```bash
until academic-refchecker --paper-list corpus.csv --no-llm --research-export out/audit --max-runtime 110m
      [ $? -ne 4 ]; do sleep 5; done
```

Windows does not deliver SIGTERM: ending the program from the Task Manager or
with `taskkill /F` is a kill. Use `--max-runtime`, or press Ctrl-Break, which
stops like SIGTERM does elsewhere. A check of one paper without
`--research-export` cannot be resumed; the same signals end it like Ctrl-C,
with exit code 4, and what was checked is printed and saved.

### Retrying failures

Failed papers are not retried on a plain resume. Add `--retry-failed` to run
them again, for example after an outage. It re-runs every paper with status
`failed` or `extraction_failed`. `--retry-failed transient` re-runs only
those whose `failure_reason` starts `rate_limited:` or `source_unavailable:`;
a paper with no reference list (`no_structured_references:`,
`no_references_expected:`) would almost always fail again, so it keeps its
row. In the web UI and desktop app, tick **Retry failed papers** and then
**Only rate-limited or unreachable sources**.

Add `--retry-indeterminate` to check again only the references for which a
source answered `failed(...)`, for example after a run that was throttled.
It works on a finished run too. Only those references are queried; their
rows are replaced, every other row is kept as it was, and the CSV, JSONL,
paper rows and summary are rewritten together. References are rebuilt from
the `reference_input` stored in the JSONL (rows written before v3.4.2 are
rebuilt from their columns). A source that answered with a bot-check page
(`failed(non_json_response)`, for example DBLP behind a "making sure you're
not a bot" challenge) is asked once when the pass starts. If it still refuses,
references whose only failed answers come from it are kept as they are and
not re-queried, since asking again would give the same answer; the pass
prints the source and how many references it kept, and the manifest session
records them as `refusing_sources` and `skipped_source_refusing`. A
reference that also has another failed answer (say, a rate-limited Semantic
Scholar lookup) is still re-verified. The manifest session records how many were
retried, recovered, still failed and changed outcome
(`sessions[].retry_indeterminate`).

`--retry-sources NAMES` limits the pass to references where one of the
named sources failed, for example `--retry-sources semantic_scholar` after a
throttled run, or `s2,dblp`. It implies `--retry-indeterminate` and takes the
same names as `--not-found-sources`. The manifest session records the list
as `retry_indeterminate.retry_sources`. In the web UI and desktop app, fill in
**Only where these sources failed** under **Retry indeterminate references**.

While it runs, a progress line goes to stderr at most every 15 s, for example
`[refchecker] retry-indeterminate 1200/4309 refs  recovered=950 papers 700/2634 elapsed 1800s eta 1h17m`.
The web UI and desktop app show the same as a second progress bar. About
every two minutes the JSONL files and the manifest are rewritten with what has
been re-verified so far, so a pass that is stopped or killed keeps it; run
`--retry-indeterminate` again to finish, and it re-asks only the references
that still hold a failed answer.

```bash
academic-refchecker --paper-list corpus.csv --no-llm --research-export out/audit --retry-indeterminate
```

### Progress

Progress goes to stderr: a line per finished paper, and at least one a minute
while long lists are being checked.

```
[refchecker] 412/2000 papers  failed=9 no_refs=2 refs=15873/16210 rate_limited=14 elapsed 5120s eta 5h28m51s
```

- `refs` gives references done and references known, over all sessions of the
  run. The list of a paper is known once the paper is started, so the second
  number grows until the last papers begin.
- `rate_limited` counts requests of this session that a source refused because
  of its rate limit.
- `eta` follows from the references per second of the last 10 minutes. Papers
  not started yet count with the average length of the lists so far. It appears
  once 20 references were looked up in the session.

### Progress without results

`--progress-only` is for blinded studies: whoever runs the check sees how far
it is, and nothing about what it found. The screen, both stdout and stderr,
shows papers, references, failed papers with the reason, rate limits and the
time left. It does not show errors, warnings, unverified or flagged
references, retractions, repeated entries, results of the citation and AI-text
checks, titles of cited works, failed lookups per source, or the number of
flagged references in a validation sample.

**It hides nothing in the files.** The export, the report and the summary are
complete, and so is the validation key: keep them from whoever must stay
blinded. For the same reason the option needs `--research-export`,
`--report-file` or `--output-file`, and it cannot be combined with `--json` or
`--debug`. In the web UI and desktop app, tick **Show progress only**; **Show
findings** on the finished run ends the blinding.

## 3. Read the outputs

| File | Content |
|---|---|
| `PREFIX.references.jsonl` / `.csv` | One row per reference. The JSONL is written incrementally; the CSV is rebuilt at the end. |
| `PREFIX.papers.jsonl` / `.csv` | One row per paper: status, failure reason, extraction method, counts. |
| `PREFIX.summary.json` | Overall, per venue/year, per extraction method, per reference type, and exclusion counts. |
| `PREFIX.summary.csv` | The venue/year table. |
| `PREFIX.journals.csv` | Per journal: how many references give a place that can be looked up, which fields are missing, and what the lookups found. See [Cited page and DOI](#cited-page-and-doi). |
| `PREFIX.manifest.json` | Tool version, git SHA, options, thresholds, model ids, seed, input hash, sessions, API call counts, LLM usage. |
| `PREFIX.checkpoint.jsonl` | Resume state: finished papers. Keep it with the outputs. |
| `PREFIX.partial.jsonl` | Resume state: single references. Only there until the run is complete. |

The summary reports every rate over two denominators: all references, and
academic-paper-like references (`reference_type` of `paper` or `thesis`). It
also counts papers with at least 1, 2 and 4 flagged references.

Check three things before using any rate:

1. `papers_failed` and `papers_no_references`. Those papers are outside the
   denominator.
2. `indeterminate_share`. If it is high, the run was throttled. Add API keys
   or local databases and rerun rather than interpret the result.
3. `excluded_or_qualified_references`, which counts `not_checked`,
   `no_title_parsed`, non-academic and low-extraction-confidence references.

## 4. Validate by hand

```bash
academic-refchecker --research-export out/audit --validation-sample 200 --seed 1
```

This can be run with the audit or afterwards. It writes:

- `out/audit.validation_sheet.csv`: the references to rate, in random order,
  with no tool verdict. Give a copy to each rater.
- `out/audit.validation_key.json`: which stratum each item belongs to. Keep
  it away from raters.

The sample has two strata: flagged references, and unflagged references the
tool verified. The second gives an estimate of what the tool missed.
`--validation-flagged-fraction` sets the split (default 0.5). Indeterminate
and unchecked references are not sampled; the key records how many were
excluded.

More strata, cells and masking, for designs that estimate precision per
stratum and period:

```bash
academic-refchecker --research-export out/audit --validation-sample 400 --seed 1 \
  --validation-strata flagged=200,indeterminate=50,metadata_discrepancy=50,unflagged_verified=100 \
  --validation-by period --validation-mask-citing-paper
```

- `--validation-strata` chooses from `flagged`, `indeterminate` (unmatched,
  with a failed source), `metadata_discrepancy` (verified, with an error
  such as a title, author, year or venue mismatch) and `unflagged_verified`.
  A reference belongs to the first of these, in that order, that it
  qualifies for, so the strata do not overlap. Give a count for every
  stratum, or none: without counts the flagged stratum gets
  `--validation-flagged-fraction` of N and the others share the rest
  equally. A stratum too small for its share passes the rest on.
- `--validation-by COLUMN` splits every stratum into cells by a row column,
  for example `paper_year` or a paper-list column such as `period`, with
  proportional allocation. Each item in the key carries its `cell` and
  `inclusion_probability`, and `frame.cells` gives each cell's population
  and sample size.
- `--validation-mask-citing-paper` leaves the citing paper's title and link
  off the sheet, so raters cannot tell its year or period. The key keeps
  them. The sheet never carries the citing paper's DOI, id or year, any
  `stratum_*` column, the cell, or the tool's verdict or flag, with or
  without masking, and its rows are in random order.

With these options the score adds `non_locatable_share_by_stratum` and
`non_locatable_share_by_cell` (Wilson intervals; raters can establish that a
work cannot be found, not that it was fabricated). Its `population_estimate`
becomes a stratified estimate: each cell's population times its rated
share. Cells with no decisive rating are listed in
`cells_without_decisive_ratings` rather than guessed. In the web UI and
desktop app, these are the **Strata**, **Split strata by column** and **Hide
the citing paper** fields under **Make validation sheet**.

Raters fill `rater_label` with `exists`, `fabricated` or `unsure`. Then:

```bash
academic-refchecker --validation-score out/audit.validation_key.json rater1.csv rater2.csv
```

The result (also saved as `out/audit.validation_result.json`) contains:

- Flag precision with a Wilson 95% interval, overall and by flag basis and
  extraction method.
- The false-omission rate among unflagged references, with its interval.
- Inter-rater agreement: percent agreement and Fleiss' kappa, plus Cohen's
  kappa for two raters.
- A stratum-weighted estimate of non-locatable references among the
  references the tool could check (`estimated_non_locatable_references`;
  `estimated_fabricated_references` holds the same value for older readers).
  Unsure ratings are left out of the point estimate (treated as missing at
  random); `bounds` gives the estimate with every unsure item counted as
  existing and as non-locatable, and `unsure_handling` says so. When unsure
  ratings are common, report the bounds.

With several raters the majority label is used; ties count as `unsure`, and
unsure items are left out of the proportions.

## 5. Report

A reproducible report states:

- The corpus definition, the list hash and seed, and how many papers failed
  or had no references, by reason.
- The share of papers per `extraction_method`, with rates shown separately.
- Both denominators.
- The share of `indeterminate` references and the not-found rule used.
- The validated precision and false-omission rate with intervals, and the
  agreement statistic.
- Tool version and git SHA from the manifest, and whether an LLM was used.

## Output schema

### `PREFIX.references.*`

In CSV, list fields are joined with `; ` and `sources_failed` is written as
`name:reason` pairs. `schema_version` is 8. Version 8 added `list_source` and
`list_retrieved`. Version 7 added the `place_*` and
`author_near_miss*` columns at the end of the row, `ref_issue`, `repeats_ref_index` and
`PREFIX.journals.csv`; no older column was renamed. Entries that repeat an earlier one are
now kept and counted in `n_repeated_references`; before, they were dropped and counted in
`n_duplicates_removed`, which is now always 0. Version 7 also reads "Doe J" as the surname
Doe in `near_miss_agree`, `near_miss_conflict` and `first_author_match`, where it used to
read J. Version 6 added the
outcomes `not_a_public_work` and `not_indexed_expected` with `outcome_reason`,
the `title_*` repair columns, `matched_by` and the `merge_*` columns. `n_not_found`
no longer includes those two outcomes: compare the summary's
`not_found_or_not_indexed` with `not_found` of an older export, and note that
citations of works never published were also in the old count. Parsing, DOI
and locator changes move references between outcomes too, so rates from
schema 5 and 6 are not directly comparable. Exports of schema 5 can still be
resumed, retried and scored. Version 3 added
`source_answers` and `n_sources_negative_counted`, limited `sources_queried`
to sources that were called, and stopped counting sources that were not
called or that failed as negative. Version 2 added `extraction_confidence`
and `n_low_confidence`, and renamed the paper status
`no_references_extracted` to `extraction_failed`.

| Column | Description |
|---|---|
| `schema_version` | Export schema version. |
| `paper_id`, `input_spec` | Identifier of the citing paper, and the list line it came from. |
| `paper_title`, `paper_year`, `paper_venue`, `paper_url` | Citing paper. Venue and year come from the list when it has those columns. |
| `extraction_method` | How the reference list was obtained (see above). |
| `list_source`, `list_retrieved` | For a list you supplied: where it comes from and the day it was retrieved. |
| `extraction_confidence` | `normal`, or `low` when the fields of this reference were split out of a free-text citation string by deterministic heuristics. |
| `ref_index` | Position in the reference list, from 1. |
| `raw_text` | Citation string as given by the source. When a source deposited separate fields and no string, it is assembled from them: `Doe (2020) Widget repair outcomes. J Example Med 12(3):300`. |
| `ref_issue` | The cited issue, from the source's structured fields. |
| `ref_title`, `ref_authors`, `ref_year`, `ref_venue`, `ref_doi`, `ref_arxiv_id`, `ref_url` | Parsed fields of the cited reference. |
| `ref_volume`, `ref_first_page` | The cited volume and first page, from the source's structured fields (JATS `volume`/`fpage`, Crossref `volume`/`first-page`) or read from the citation string (`2015;26(2):123`, `26 (2015) 123`, `26(2), 123-130`). Used only by the [occupied-locator check](#occupied-locator-check); no checker compares them. |
| `reference_type` | `paper`, `book`, `thesis`, `dataset`, `software`, `web`, `standard`, `report`, `meeting_abstract`, `guideline`, `instructions_for_use`, `regulatory`, `trial_registration` or `other`. Heuristic and descriptive only: it never changes the outcome or verdict. See [Reference types](#reference-types). |
| `academic_like` | True for `paper` and `thesis`. |
| `pre_indexing_era` | True when the cited year is before 1966, when routine MEDLINE indexing began. A database negative is weak evidence for these references; empty when the year is missing. |
| `outcome` | `verified`, `not_found`, `not_indexed_expected`, `not_a_public_work`, `indeterminate` or `not_checked`. |
| `outcome_reason`, `outcome_reason_text` | For `not_a_public_work`: `personal_communication`, `unpublished_data`, `data_on_file` or `approval_letter`. For `not_indexed_expected`: `language_marker`, `publisher_place`, `report_number`, joined with `; `. The second column has the words in the citation that gave it. |
| `verdict` | `verified`, `verified_with_warnings`, `verified_with_errors`, or the outcome. |
| `error_codes`, `warning_codes`, `info_codes`, `error_details` | Findings of the shared checker (title, author, year, venue, doi, url, unverified, …). |
| `minor_error_codes` | The subset of `error_codes` whose difference is only a spelling variant (case, diacritics, symbols, British/American or unit spelling such as Colour/Color, micron/μm). They still count as errors. |
| `matched_source`, `matched_id`, `matched_url` | Database and record that matched. |
| `matched_title`, `matched_authors`, `matched_year`, `matched_venue` | Metadata of the matched record. |
| `matched_by` | `locator` when the record was matched by first author, journal, year, volume and first page because the cited title is a translation; `title_similarity` is the real one. Otherwise empty. |
| `verified_by` | All sources that confirmed the match, when more than one did. |
| `ref_doi_source` | Where the reference's DOI came from: `cited` (written in the citation), `publisher` (a Crossref deposit whose DOI the citing publisher asserted), `crossref` (a Crossref deposit whose DOI Crossref's own matching asserted), `supplied` (given in `citation_doi` of a list you supplied, and not in the citation text), `matched` (no DOI was cited; the matched record has one), or empty. A `crossref` DOI implies the work was already found, so audits limited to references with identifiers should not treat it as independent. |
| `title_repaired_from_doi`, `title_as_parsed` | True when the title was read from the record of the cited DOI, and the title as first parsed. `ref_title` is then the record's title and `title_similarity` is 1.0 by construction: it is not independent evidence. |
| `title_repair_doi`, `title_repair_match`, `title_repair_similarity` | The DOI used, `exact` or `fuzzy`, and how similar the citation text is to the title. |
| `merge_title`, `merge_doi`, `merge_source` | With the warning `possible_deposit_merge`: the work the cited title belongs to. The `matched_*` columns hold the work of the DOI. |
| `title_similarity` | 0–1 similarity between cited and matched title. |
| `author_match`, `first_author_match` | Whether the author lists agree, and whether the first surnames agree. |
| `year_delta` | Cited year minus matched year. |
| `sources_queried` | Sources that were called for this reference. |
| `sources_failed` | Sources that were called and could not answer, with the reason. |
| `n_sources_negative` | Sources that were called and gave a valid answer without a match. |
| `n_sources_negative_counted` | The negative answers that count toward `--not-found-min-sources` (all but those of optional sources unless `--not-found-sources` is set). |
| `source_answers` | Every source's answer: `name:state`, with the reason for `failed`, `not_applicable` and `skipped` (for example `crossref:negative; datacite:not_applicable(no_doi); semantic_scholar:failed(rate_limited)`). The same string in CSV and JSONL. See [Not found, or could not check](#not-found-or-could-not-check). |
| `source_queries` | What each source was asked for this reference and how many records came back, in order: `source/kind: query -> hits` (for example `pubmed/esearch: anatomy[ti] AND ... -> 0`), with `failed` for a lookup that raised. Kind is `search`, `bibliographic`, `doi`, `arxiv`, `title_match` or `esearch`. A `0` is a negative answer only where `source_answers` says `negative`: some sources return an empty list when they fail. Up to 40 queries of up to 300 characters each. Descriptive only. |
| `near_miss_source`, `near_miss_title`, `near_miss_id` | For `not_found` and `indeterminate` rows: the record, among those the sources returned, that is closest to the citation (by title similarity, then by agreeing fields), with its source and DOI or source id. Empty when no source returned a record. |
| `near_miss_title_similarity` | 0–1 similarity between the cited title and that record's title. |
| `near_miss_agree`, `near_miss_conflict` | The fields of that record that agree or conflict with the citation, from `title` (at least 0.9 / below 0.5), `first_author`, `year` (±1), `venue`, `volume` and `pages` (the cited page inside its range). A garbled citation of a real work agrees on most fields; one that mixes details of several works agrees on some and conflicts on others; one with nothing similar conflicts everywhere or has no candidate. Descriptive only. |
| `hallucination_verdict`, `hallucination_explanation` | Result of the shared hallucination policy, when it ran. |
| `deciding_stage` | `deterministic`, `llm` or `llm_web_search`. |
| `evidence_url` | Link supporting the outcome. |
| `locator_check` | For `not_found` rows: `occupied` (an article is at the cited journal, volume and page), `free` (every lookup answered and nothing indexed is there), `failed` (a lookup failed, or the volume was too large to read), `not_applicable` (the citation gives no journal, volume and page, or the page is a supplement page or e-locator such as `S45`, `e123` or `1234A`, or the issue is a supplement). Other rows: `not_checked`. Descriptive only. See [Occupied-locator check](#occupied-locator-check). |
| `locator_occupied_by_title`, `locator_occupied_by_doi`, `locator_source` | The article at the cited locator, and whether PubMed or Crossref named it. |
| `locator_title_similarity` | 0–1 similarity between the cited title and that article's title. |
| `locator_same_first_author` | Whether that article has the cited first author: the same surname, and the same first initial when both give one. `true` can mean the cited work itself, listed under another translation of its title. Empty when the citation or the record names no author. |
| `locator_query` | The queries actually sent, in order, separated by ` \| ` (for example `pubmed: "J Example Stud"[journal] AND 48[vi] AND 214[pg]`), so that a `free` or `occupied` result can be audited. |
| `flagged`, `flag_basis` | Candidate for manual review, and why (`not_found`, `not_indexed_expected` or `hallucination_likely`). |
| `from_cache` | The result was reused from an identical reference in another paper of this run. |
| `checked_at` | UTC timestamp. |
| `place_testable`, `place_missing_fields` | For every row, from the citation alone: whether it gives a place that can be looked up (a DOI, or a journal, volume and first page outside a supplement), and which of `journal`, `volume`, `first_page` and `doi` are missing. |
| `place_result` | One result for the printed page and the printed DOI. See [Cited page and DOI](#cited-page-and-doi). |
| `place_text` | The finding in the words shown to users. |
| `place_supplement_not_excluded` | `true` when the page belongs to another article and the issue numbers could not be compared: a supplement with its own page numbers could hold the cited work. |
| `place_page_result`, `place_page_reason`, `place_page_title`, `place_page_pages`, `place_page_doi`, `place_page_source` | The result for the printed page, why, and the article found there. |
| `place_doi_result`, `place_doi_reason`, `place_doi_title`, `place_doi_source` | The result for the printed DOI, why, and the work it names. |
| `author_near_miss`, `author_near_miss_count` | Whether the cited first author has another article in the same journal and volume, within a year of the cited year: `found`, `several`, `none`, `lookup_failed`, `not_checkable` or `not_checked`. |
| `author_near_miss_title`, `author_near_miss_pages`, `author_near_miss_doi`, `author_near_miss_source`, `author_near_miss_text` | That article (with several, the one with the closest title). A hint, never a match. |
| `place_query` | The queries needed for these columns, in order. An answer that is already known is not asked for again. |
| `stratum_<column>` | Extra columns from a CSV paper list (JSONL only). |

### `PREFIX.papers.*`

| Column | Description |
|---|---|
| `paper_id`, `input_spec`, `spec_type` | Paper and how its list line was classified. |
| `status` | `ok`; `extraction_failed` (no reference list could be obtained); or `failed` (any other error, such as a source that could not be reached). |
| `failure_reason` | Why a paper is not `ok`. |
| `paper_title`, `paper_year`, `paper_venue`, `paper_url` | Paper metadata. |
| `extraction_method`, `extraction_notes` | Reference source and anything notable about it. |
| `list_source`, `list_retrieved` | As on the reference rows. |
| `n_references`, `n_academic_like` | Denominators. |
| `n_verified`, `n_not_found`, `n_indeterminate`, `n_not_checked`, `n_not_a_public_work`, `n_not_indexed_expected` | Outcome counts; they add up to `n_references`. |
| `n_low_confidence` | References with `extraction_confidence` `low`. |
| `n_with_errors` | Verified references with a metadata error. |
| `n_flagged`, `n_flagged_academic_like` | Flag counts. |
| `n_repeated_references` | Entries that repeat a work listed earlier. They are checked and counted; `repeats_ref_index` on the reference row names the first entry, so they can be left out of a count of works. |
| `elapsed_seconds`, `completed_at` | Timing. |

### `PREFIX.manifest.json`

`tool_version`, `git_sha` (embedded in installed builds at build time, from
git in a source checkout), `status`, `deterministic_no_llm`, `model_ids`,
`seed`, `input_list_sha256`, `input_count`, `structured_sources`, `extra_sources`,
`thresholds`, `config` (credentials replaced by `<set>`), `counts`,
`excluded_or_qualified_references`, `supplied_reference_lists` (for lists you
supplied: origins, dates, counts and a hash), and `sessions`. Each session has start and
end time, status (`stopped` and a `stop_reason` after SIGTERM or `--max-runtime`), exit code, papers resumed and
processed, `references_reused` (saved references of unfinished papers), API call counts per
source (including `pubmed`) and LLM usage, and the `tool_version` and
`git_sha` that ran it, so a run resumed with a newer version shows which
rows each version wrote. While a run is going, the manifest is rewritten
about once a minute (`updated_at`), so a session that is killed still shows
its counts and API calls up to then. A session that never wrote a final
status is marked `aborted` by the next one, which also sets its
`papers_processed_this_session` from the checkpoint when that is higher
(flagged `papers_processed_from_checkpoint`). The summary adds
`source_answer_counts` (states per source over all references) and
`source_answer_counts_unmatched` (over unmatched references only), which
show how much each source contributed and how often it failed.

### Occupied-locator check

A citation that gives a journal, a volume and a page names a place in the
published record. For every `not_found` reference that has all three, the
export asks what is published there. First it asks PubMed for an article in
that journal volume that starts on the cited page, then for the articles of
the volume whose page range contains it (volumes of up to 1,500 records). It
then asks Crossref the same way.

- `occupied` means the cited page belongs to a different article. This is
  common in fabricated and chimeric citations: a plausible title on a real
  journal, with a volume and page that belong to another paper. A high
  `locator_title_similarity` instead means the cited work is there and the
  verification missed it, and `locator_same_first_author` that it may be there
  under another translation of its title.
- `free` means nothing indexed covers the page. This is typical of
  unindexed works such as regional journals and old volumes.

Supplement pages and e-locators (`S45`, `e123`, `1234A`, or any page in a
`(Suppl …)` issue) are `not_applicable`. Supplement abstracts are mostly
unindexed, and e-locators are article numbers rather than pages, so "nothing
indexed there" would say nothing. `locator_query` records every query sent.

The check never verifies a reference and never removes a flag. It has one
effect on an outcome: `not_indexed_expected` becomes `not_found` when the
article at the cited place does not have the cited first author. It runs in the same worker as the verification,
uses the same contact details and per-host spacing as the verification
sources, and runs again on rows that the `--retry-indeterminate` pass leaves
`not_found`.

### Another work by the same authors

When a source does not hold the cited work, its search often returns another
paper by the same authors. Such a record is not taken as the cited work unless
an identifier in the citation (DOI, PMID, PMCID, arXiv id) or the volume and
first page are the record's own:

| Title of the record | Volume and first page | Result |
|---|---|---|
| Similarity below 0.5 | not both the same | another work |
| Similarity from 0.5 to 0.8 | both different | another work |
| Similarity from 0.5 to 0.8 | not given, or only one differs | the cited work, with a title error |
| Any | both the same, or an identifier agrees | the cited work, with a title error where the titles differ |

The reference then goes on to the other sources and is `not_found` when none has
it. The source's answer counts as `negative`. The record is shown as a hint
("Semantic Scholar has another work by the cited authors ...") and in the
`near_miss_*` columns when it is the closest one. Nothing calls the reference
fabricated for this reason: an author may have given a real work a wrong title.

An identifier alone does not make a match either. When the record of the cited
DOI or PMID has another title (similarity below 0.5) and none of the cited
authors, the work is searched for again by its text, without the identifier:

- Found: it is matched, with the error "Cited DOI ... belongs to a different
  work". This is what a mistyped DOI on a real reference looks like.
- Not found: it is unverified (`not_found` or `indeterminate`) with the same
  error.

`error_codes` then holds `doi` or `pmid`. The record is kept as the match when a
group is cited or listed as author, when names or the title are in another
script, or when the citation text holds the record's title (a chapter cited with
the DOI of its book). Authors are compared with their initials: "J Kim" is not
"Sung Kim", while "Alvarez" may be "Robert Alvarez Ochoa". In 480 references of
published papers whose DOI came from the publisher (Crossref, December 2026) the
rule applied once, to a DOI that is wrong in the paper. A title of up to three
content words ("Outcomes of dialysis access") is matched only when an author or
the journal agrees too.

`outcome` is `verified` when the cited work was found, also when the citation
has errors. Use `verdict` (`verified_with_errors`) or `error_codes` to tell a
clean match from one with a wrong title or author list. A wrong PMID is noticed only when PubMed is asked, which
is not the case when another source has matched the reference first.

The similarity is computed after typing errors and shortened words are set
right. A title cut at the colon, a subtitle alone, and a record title that
stands word for word in the citation text count as the same title. Roman and
Arabic numerals, and Greek letters and their names, are equal. A title that only
leaves words out ("ESC guidelines on heart failure") scores at least 0.5, so
only a contradicting volume and page make it another work.

The limit of 0.5 comes from public metadata (Crossref and OpenAlex, December
2026). Of 172 works, 95% of the most similar titles by the same first author
within one year were below it. Of 686 correct titles with one word replaced by
a random one, 2% were below it, and 5% of those with three random typing
errors; at 0.6 these would be 19% and 14%. Of 499 preprints, 7% were published
under a title that falls below it: cite such a preprint with its DOI or arXiv
id. A translated title is matched by its place in the journal, not by title.
In live checks none of 173 correct references changed its status through this
rule: 98 random ones from PubMed and Crossref, 39 of those renamed preprints
(the preprint record itself was found), and the 36 correct ones of the
[regression set](../tests/fixtures/detection_regression/README.md).

### Cited page and DOI

For every reference that was searched for and has no match (`not_found`,
`not_indexed_expected` and `indeterminate` rows), and for one whose printed DOI
led to a different work, RefChecker looks up what stands at the printed page and
which work the printed DOI names. The CLI, the WebUI and bulk runs show the same
sentence as a note, for example: Page 300 of volume 12 belongs to another
article: "Title" (pages 295-305, doi:10.5555/example).

| `place_result` | Meaning |
|---|---|
| `cited_work` | A work with the cited title is there. The verification missed it, or another field is wrong. |
| `other_work` | The page or the DOI belongs to another work. |
| `mixed` | One of the two is the cited work's and the other is not. |
| `unclear` | Something is there, but it may be the cited work or may only share the page. `place_page_reason` says why. |
| `ambiguous` | Page numbers repeat in the volume and the citation gives no issue that would decide. |
| `not_registered` | doi.org says that the DOI does not exist, and the page gave nothing more. |
| `nothing_indexed` | Every source answered and lists nothing there. |
| `lookup_failed` | A source did not answer. This says nothing about the reference. |
| `not_checkable` | The citation gives no such place (see `place_missing_fields`), it is in a supplement, or the volume is too large to read. |
| `not_checked` | No lookup ran, because the reference was matched or was not searched for. |

"Belongs to another article" is said only when all of these hold: the journal is
the same one, the year is within one year, no author can be on both lists, the
titles differ, and the two works cannot simply share a page. The issue numbers
must also agree, or the volume must number its pages through. An article that
starts on the cited page is `unclear` when the citation gives no last page,
because a letter or a news item may stand on the same page. E-locators such as
`e123` are compared as article numbers.

There is no result "impossible". The indexes leave out supplements, letters and
whole issues, so they cannot show that a page does not exist. Only a DOI can be
ruled out, by doi.org.

Limits:

- A statement about a page can still be wrong when the source has wrong page
  numbers, or when the cited item is a short one inside the page range of a longer
  article and is missing from the index. Treat it as a reason to look the work up.
- A matched reference is not looked up. Its `place_doi_result` is filled only
  from the record that matched, when that record has the printed DOI.
- Results reused from a cache written by an older version have no note until the
  reference is verified again.
- `place_page_*` and `locator_*` answer similar questions with different rules and
  can differ. The `locator_*` rules are unchanged.

The findings never verify a reference, change its status or outcome, count as an
error or reach the hallucination check. Lookups use PubMed and Crossref (and
DataCite and doi.org for a DOI) within the usual request spacing. Answers are
kept for the run, a source that fails twice in a row is left alone for 30 seconds,
and no request is sent for a reference after 25 seconds. In the web app, which gives up
on a reference after 90 seconds, no lookup starts later than 55 seconds after the search began.

`PREFIX.journals.csv`, and `place_testability_by_journal` in the summary, count the
rows per journal twice: by the journal of the citing paper (`journal_role`
`citing`) and by the cited journal (`cited`). Use `n_testable` as the denominator
when you compare journals: some journals print no volume or page.

### Reference types

`reference_type` separates kinds of reference that bibliographic indexes
mostly do not hold, so that rates can be reported for journal and conference
papers alone. Cues, in order:

| Type | Cues |
|---|---|
| `trial_registration` | A registry link or identifier (ClinicalTrials.gov NCT number, ISRCTN, EudraCT and similar) without a DOI or journal. |
| `regulatory` | A regulator's site or name (510(k) clearances, adverse-event databases, safety notices) without a DOI. |
| `instructions_for_use` | Instructions for use, package inserts, user manuals. |
| `other` (legal) | A court opinion (`A v. B, 509 U.S. 579 (1993)`, `(9th Cir. 1997)`) with no journal or DOI. |
| `software` | Statistical software cited as such (`R Core Team`, SAS Institute, StataCorp, IBM SPSS, a user's guide) with no journal or DOI. |
| `meeting_abstract` | An `[abstract]` marker, "abstract presented at" or a trailing `Abstract.`; a meeting named as the venue (`Scientific Assembly`, `Annual Scientific Meeting`, `Annual Congress`) with no journal, DOI or "Proceedings"; the RSNA programme issue (`221(P):512`); or a supplement issue (`62(Suppl 1):`) with S-numbered pages, A-pages (`1234A`, `A123`) or numbered abstract locators (`ehz745.0123`). A journal whose own title contains "Suppl" is not a supplement issue. |
| `guideline` | Practice guidelines, recommendations, standards of care, position and consensus statements from a society, panel or working group. |
| `report` | A report or guidance document of an official public-health body (CDC, NICE, AHRQ, WHO including WHO IRIS links, ministries and departments of health), or a numbered guidance or publication series (`[IPG579]`, `Publication No.`), with no journal or DOI. Acronyms such as `NICE` count only as the author or publisher, since they also name methods. |
| `book` | A chapter (`In: … (eds)`, `Chapter 12`), an edition, `City: Publisher` or a Vancouver imprint (`Boston: Little, Brown; 1983`), when nothing names a journal. |
| `web` | A URL with an access date and no journal or DOI. |

A definite type from the source (BibTeX or JATS book, thesis, report,
dataset, software, standard) is kept. Typing is descriptive: the same lookup
gives the same outcome and verdict whatever the type, and only the
academic-like denominator uses it. Check it in the validation sample.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Every paper was processed and yielded references. |
| 1 | Configuration, start-up or other fatal error. |
| 2 | The run finished and some papers, but not all, are not `ok`. See `papers.csv`. Only with `--research-export`. |
| 3 | No paper yielded references: a single paper whose bibliography could not be extracted, or a list in which every paper failed. |
| 4 | Stopped by SIGTERM or `--max-runtime`. What was checked is saved; the same command resumes. |
| 130 | Interrupted with Ctrl-C or a second signal. What was checked is saved; the same command resumes. |

The codes are the same for every way of running the checker. Without
`--research-export` there is no per-paper table, so a list in which only some
papers failed exits 0 and records the failures in the report
(`extraction_failed` records); code 3 still applies when nothing was
extracted at all.

## Caveats

**Extraction errors look like fabrication.** A title cut at a line break, two
references merged, or a header parsed as a reference will not be found in any
database. Badalova and Mayr (arXiv:2607.22693) compared several detection
tools, this one included, and name reference-extraction errors, incomplete
metadata, limited database coverage and inconsistent verification results as
the main limits. Prefer structured sources and author-supplied files, report
rates by `extraction_method`, and expect PDF-derived rates to be higher for
reasons unrelated to fabrication.

**Database coverage is uneven.** Books, theses, reports, standards, datasets,
software, non-English work and very recent preprints are often absent from
Crossref, OpenAlex, Semantic Scholar and DBLP. So are meeting abstracts,
guidelines, manufacturer instructions, regulatory documents and trial
registrations, which are common in clinical reference lists. That is why the
academic-like denominator exists. `reference_type` is a heuristic and is
worth checking in the validation sample.

**Some sources only cover one field.** DBLP, ACL Anthology, OpenReview and
the proceedings indexes hold computer-science venues. Their "no match" for a
biomedical work says almost nothing. Read `source_answers` before trusting a
`not_found` outside computer science, and use `--not-found-sources` to count
only general or biomedical indexes.

**A real title does not make a real reference.** A reference can combine a
real title with invented authors or venue. Those are `verified` with
`author` errors rather than `not_found`. If your definition of fabrication
includes substantial author mismatches, select them from `error_codes`,
`author_match` and `first_author_match`, and validate them the same way.

**Structured sources have their own gaps.** Crossref deposits depend on the
publisher and frequently carry only the first author. PMC covers its
open-access subset. OpenAlex outgoing citations contain only resolved works
and cannot show a fabricated reference.

**Unparsed references are excluded, not cleared.** A citation string that
could not be split into fields is `not_checked`. A corpus where many
references are `not_checked` has a smaller effective denominator than
`n_references` suggests; `no_title_parsed` in the summary gives the count.

**Heuristically parsed references are flagged more often.** References with
`extraction_confidence` `low` were split out of free text without an LLM.
Report flag rates with and without them, and oversample them in validation
if they are a large share of the corpus.

**Throttling changes the result.** Without API keys or local databases a large
run produces many `indeterminate` references. They are excluded from flags, so
a throttled run under-reports. Compare `indeterminate_share` between runs
before comparing rates.

**LLM stages are not deterministic.** With an LLM enabled, extraction and the
hallucination review can differ between runs. Record the model ids from the
manifest, and use `--no-llm` when exact reproducibility matters more than
recall.

**Duplicates across papers are independent observations of one lookup.** The
same reference cited by many papers is verified once and reused
(`from_cache`). An error in that lookup repeats in every paper citing it.

**The databases change.** A reference not found today may be indexed later,
and records get corrected. Keep the manifest date with any published figure.

## Replicating published designs

### Proceedings audit with paper-level thresholds

Russinovich, Kumar and Salem, *Phantom References: Hallucinated Citations That
Survive Peer Review at Top-Tier Conferences* (arXiv:2607.00738), audit accepted
camera-ready papers from ICLR, ICML, NeurIPS and USENIX Security. They count
identity-level failures (no matching work, or a substantial author-list
mismatch), exclude ordinary drift in venue and year, report rates over all
references and over academic-paper-like references, and report the share of
papers with at least one and at least two likely hallucinated references.

To follow that design:

```bash
academic-refchecker --openreview iclr2025 --openreview-status accepted \
  --llm-provider anthropic --research-export out/iclr2025 --validation-sample 300 --seed 1
```

or pass a CSV of accepted papers with `venue` and `year` columns to
`--paper-list`. Use `papers_with_ge1_flag` and `papers_with_ge2_flags` from
the summary, both denominators, and the per-venue/year table. Their pipeline
escalates unresolved references to web-search re-verification, which
corresponds to running with an LLM provider rather than `--no-llm`;
`deciding_stage` then shows which references were decided at that stage.

### Large preprint and repository corpora

Zhao et al., *LLM hallucinations in the wild: Large-scale evidence from
non-existent citations*, audit 111 million references across 2.5 million
papers from arXiv, bioRxiv, SSRN and PubMed Central, matching against an index
built from Semantic Scholar and OpenAlex. A design at that scale needs local
database snapshots rather than live APIs:

```bash
academic-refchecker --update-databases --database-dir ~/refchecker-db
```

```bash
academic-refchecker --paper-list pmc_sample.csv --sample 20000 --sample-stratify-by year --seed 1 \
  --database-dir ~/refchecker-db --no-llm --not-found-min-sources 2 \
  --research-export out/pmc --validation-sample 400
```

PMC ids resolve to JATS reference lists, so no PDF parsing is involved for
that part of the corpus. Sampling by year gives the time series; the
false-omission estimate from the validation step bounds what a conservative
count misses.

### Journal samples by DOI

For a journal or publisher sample, list DOIs. PMC full text is used where the
article is in PMC, and Crossref deposits otherwise. Check
`by_extraction_method` in the summary: a journal whose publisher deposits no
references will show up as failed papers with `no_structured_references`, and
those need PDFs instead.

## Path parity

Research mode lives in the shared core (`refchecker.core.corpus`,
`research_export`, `validation`, `research_cli`, `benchmark`) and is driven by
the bulk pipeline that the CLI, the bulk scripts and the Web UI batch runner
share. Verification, matching and the hallucination policy are unchanged; the
export reads their results.

The CLI, the web UI and the desktop app run the same sequence
(`research_cli.build_research_run` → `run_research`, and
`benchmark.run_benchmark_file` for benchmarks), so the same paper list and
options give the same rows, summary and manifest on every path. Each web run
records the equivalent CLI command in its manifest, so it can be reproduced
from the terminal. `tests/unit/test_research_webui_parity.py` runs the same
input through both paths and compares the files.

## In the web UI and desktop app

Everything in this guide is also available in the web UI and the desktop app:

- **Run an audit**: open **Bulk**, tick **Research export**, paste identifiers
  or upload a CSV/TXT/TSV paper list, and set the same options as the CLI
  (deterministic no-LLM mode, structured sources, not-found minimum sources,
  sample N with a stratify column and seed, retry failed papers, contact
  e-mail and NCBI key). Progress streams live; **Stop** keeps every finished
  paper and every reference already checked, and **Resume** continues the run, like re-running the CLI command.
- **Download the export** from **Research & Benchmark** in the sidebar:
  `references.csv`/`.jsonl`, `papers.csv`, `summary.json`/`.csv` and
  `manifest.json`.
- **Validate by hand**: **Make validation sheet** (N, flagged fraction, seed)
  is `--validation-sample` on the finished export. **Score rater sheets**
  takes the completed sheets (and, for a key from elsewhere, the key file) and
  shows flag precision and the false-omission rate with Wilson 95% intervals
  and Cohen's or Fleiss' kappa — the same as `--validation-score`.
- **Benchmark**: the **Benchmark** tab uploads a labelled CSV/JSONL/JSON file,
  shows the detected label, text and group columns with dropdowns to override
  them and the label values to count as fabricated, and runs it with a sample
  size, seed and `--benchmark-max-failed-sources`. Results show the confusion
  matrix and precision, recall and false-positive rate for each rule, the
  per-group breakdown and the indeterminate / extraction-failed counts;
  `results.jsonl` and `summary.json` can be downloaded.

Differences from the CLI, all on the server's side:

- Paper lists hold identifiers and URLs only (arXiv IDs, DOIs, PMIDs, PMCIDs,
  OpenAlex IDs, `http(s)` links). Local file paths, folders and globs are
  rejected, because the server must not read its own disk on a user's behalf.
  Use the CLI for local PDFs. A web run is limited to
  `MAX_RESEARCH_PAPERS` papers (default 5000, set on the server); use **Sample** or the
  CLI for larger corpora.
- Runs are stored under the app's data directory
  (`<data dir>/research_runs/<user>/<run id>/`), with names chosen by the
  server. On a multi-user server a run, its files and its WebSocket progress
  are visible only to the user who started it, and the run uses that user's
  own LLM and Semantic Scholar keys, resolved exactly as for a normal check.
- The contact e-mail and NCBI key are used for that run only. They are kept in
  memory for the worker thread, never written to disk, and the manifest
  records only whether they were set.
