# 🆕 Release Notes

Release highlights for the RefChecker desktop app and the shared verification engine.
The newest build is first. For every build (including patch releases), see the
[full release list](https://github.com/markrussinovich/refchecker/releases).

## Latest release highlights

### v3.4.25 · desktop v0.14.3 — no silent gaps in research runs

**New**
- **Run-together citations are read.** Some journals deposit reference lists without the marks between author, title, journal and year ("Doe J A.Title J Example Med 201525(3):123-130"). They used to be skipped as unreadable. Author lists that end in a colon or hold "Jr" are read as well.
- **A reference list refused by a source is asked for again** at the end of the same run, and a longer waiting time set by the server is respected.
- **The end of a run says what it could not look at**: papers whose reference list could not be fetched, by name, and the number of references that were never looked up. The web app shows the same.

**Changed**
- To look up citations that an earlier run skipped, start a new export: finished papers are not read again.

### v3.4.24 · desktop v0.14.2 — other people with the same surname

**Fixes**
- A wrong DOI or PMID is now recognised when a cited author merely shares a surname with an author of the other work ("J Kim" and "Sung Kim").
- Authors with two surnames ("Alvarez" for "Alvarez Ochoa") and author names read wrongly from a citation no longer make a correct DOI look wrong.
- A very short, general title is matched only when an author or the journal agrees too.
- "Cited DOI belongs to a different work" is no longer said of references whose authors are written in another script.
- Verification logic version 20: references checked by an earlier version are looked up again once.

### v3.4.23 · desktop v0.14.1 — an identifier of another work is no match

**Changed**
- **A DOI or PMID that belongs to a different work no longer counts as a match.** When neither the title nor any author agrees with the identifier's record, RefChecker searches for the cited work by its text and reports the identifier as wrong. A real reference with a mistyped DOI is now found by its title instead of being compared with the wrong paper.
- Verification logic version 19: references checked by an earlier version are looked up again once.

**Fixes**
- A record found by its PMID is now compared with the cited title.

### v3.4.22 · desktop v0.14.0 — long runs that continue where they stopped, stricter title matching, your own reference lists

**New**
- **Stopped list runs continue within a paper**: finished references are kept in `PREFIX.partial.jsonl`, so only the lookups in progress are repeated. Reviews by a model are repeated for papers that were not finished.
- **`--max-runtime TIME`** ends a list run cleanly, saves the work and says how to continue (exit code 4). A stop request from the system does the same.
- **`--progress-only`**, and **Show progress only** in the web app, keep findings off the screen for blinded studies. The saved files are complete.
- **Your own reference lists**: a CSV or TSV with one citation per row, its source and the date you retrieved it, for `--paper`, `--paper-list` and research runs in the web app. Both are in the export (schema 8).
- **A public test set for detection** (73 references) is checked before each release. It is a tripwire for regressions, not a measure of accuracy.

**Changed**
- **Another work by the same authors is no longer taken for the cited one.** A real author list with an invented title used to be "verified with a title error". It is now unverified, with a note naming the article found, unless a DOI, PMID or arXiv id, or the volume and first page, agree. An author can also have given a real work a wrong title, so this alone never counts as fabricated.
- **Medical references without a DOI** are confirmed through PubMed's citation matcher when every field agrees, which saves asking the other sources.
- Progress of list runs counts across sessions, the time left is steadier, and a line appears at least once a minute.
- Verification logic version 18: references checked by an earlier version are looked up again once.

**Fixes**
- List runs now use local OpenAlex, Crossref, DBLP and ACL databases; they used only the Semantic Scholar one.
- A record found by a DOI in Semantic Scholar is now compared with the cited title.
- A progress file cut off in the middle of a character no longer stops a run from continuing.
- Ctrl-C pressed just as a check starts no longer drops finished references from the summary.

**Privacy**
- The developer's personal address was removed from requests to other services and from the desktop app's details.

### v3.4.21 · desktop v0.13.0 — every control checked, a complete command line, notices on cited works, chatbot-text traces

**New**
- **Notices on cited works**: **Check for retractions** also finds withdrawals, expressions of concern, corrections and the journal version of a cited preprint, from Crossref (with Retraction Watch), OpenAlex and arXiv. On the command line: `--check-retractions`. A lookup that fails is shown as "not answered", never as "none retracted".
- **What stands at the cited place**: when no source has a reference, a note says which article is at the cited page or DOI, for example "Page 300 of volume 12 belongs to another article". A second note can name another article by the same first author in that volume. These notes are hints and never change a verdict.
- **Leftover chatbot text**: finds citation codes, `utm_source=chatgpt.com` links and phrases such as "As an AI language model, I", and quotes each one with its page.
- **Content Credentials**: validates the signature in a PDF and in its JPEG pictures, and names the signer. Pictures can also be checked for OpenAI's marks with your own OpenAI key; text is never sent.
- **Claude, ChatGPT and Gemini text watermarks**: the app now says plainly that it cannot read them, why, and where to ask the vendor for access.
- **Command line**: `--json`, `--report-file -`, `--paper -` (piped input), `--version`, separate keys for the model and the hallucination check, documented exit codes, and the AI-text and watermark checks. Results go to stdout and everything else to stderr. Ctrl-C keeps partial results.

**Changed**
- **References listed twice** are all checked and counted, on every path, and the later one names the first. Totals can be higher than before for such lists.
- **Bulk runs** use the same comparison as single checks, and reuse a result only for the same citation.
- **"Likely hallucinated" needs a search.** A model that did not search the web, or whose search failed, can no longer give that verdict, and no rule based on words in its explanation can raise one.
- **Models**: prices and defaults follow the providers' current pages; an unknown price is shown as unknown. The default Azure deployment is `gpt-6-luna`. Only the model you chose judges hallucinations.
- **Prompts** mark the text of a paper as data, so that it cannot give the model instructions.
- **AI-text scores** are no longer given for text that is not in English, and are worded as scores, not as authorship.
- **Research export schema 7**: `place_*`, `author_near_miss*`, `ref_issue` and `repeats_ref_index` columns, and counts per journal in `PREFIX.journals.csv`. `n_duplicates_removed` is always 0, because repeats are kept (`n_repeated_references`).
- Verification logic version 17: references checked by an earlier version are looked up again once, so first checks after the update take longer.
- **Limits**: a cited page over 10 MB, a cited PDF over 60 MB or a paper over 100 MB is reported as too large.

**Fixes**
- Counts and statuses agree between the summary, lists, sidebar and exports. Undo puts a reference back in its place, and cancel says when it failed.
- More citation styles are read correctly without a model, and different works with the same title are no longer skipped.
- Citations assembled from Crossref fields keep the volume, issue and page.
- A reprint, or a journal name misspelled in one database, no longer counts against a correct citation: another source is asked first.
- "Cited differently in an earlier check" is now a note in the web app instead of a warning, so its counts match the command line.
- A group or study name set against a list of persons gives a note instead of an author error.
- A citation that cannot be read into fields, for example in Chinese or Cyrillic script, is unverified with that reason.
- A cited web page that does not answer is no longer called "non-existent".
- Papers with the same file name in different folders keep separate entries in a bulk report.
- Three AI-text detectors that always failed work again, and so does the side-by-side comparison.
- A key goes only to the provider and address it was entered for. Deleting a model in use gives an error instead of switching provider.

**Security and privacy**
- Links from a paper can no longer make RefChecker open private network addresses, and only administrators of a shared server can use an internal model address.
- On a shared server, sentences from one user's manuscript are no longer stored with shared references.
- A reference in the shared library counts as verified only when the server itself checked it. Entries from earlier versions stay listed but are not reused.
- Titles of references can no longer run code in the 3D graph, and unsafe links are not made clickable in reports.
- Requests to outside services no longer carry a developer's e-mail address.

**Not measured or not tested**
- No real language model was used in testing, only stand-ins. The accuracy of the model-based checks and of the AI-text detectors has not been measured.
- The interface was tested in Chromium only.

### v3.4.20 · desktop v0.12.0 — new interface, citation check, full-text finder and dataset curator

**New**
- **Citation check**: open a finished check and choose **Open citation check** to see the paper beside its references and claims.
  - References are grouped as consistent, minor inconsistency, major inconsistency or could not check.
  - Claims: your configured language model compares each sentence with the work it cites, read from its open-access text, its abstract or a PDF you supply. Results are supported, partly supported, contradicted, inconclusive or not checked, always with a reason. Every quote shown was found word for word in the source by code; without one the result is inconclusive.
  - You set the limit before anything is sent to a model. On the command line: `--check-claims`, and `--evaluate-claims` to score it on claims you labelled. See `docs/CITATION_CHECK.md`.
- **Full text and datasets**, in the sidebar:
  - Find an open-access copy and its supplementary files by DOI, PMID, PMCID, arXiv ID or title (`--find-full-text`). Paywalls, logins and bot checks are not bypassed.
  - Extract the fields you define from papers into a table (`--curate`, `--propose-schema`). Every value keeps the quoted text, page or cell it came from. Export to XLSX or CSV.
- **New interface** for the web and desktop app: the top bar, menus and dialogs are clear glass; references, tables and PDFs stay on solid surfaces. Every verdict has its own shape, word and colour. Reference cards show the reason first, with the cited and found values side by side. Text contrast meets WCAG AA in both themes, and **Settings, General** has a **Reduce transparency** switch.

**Changed**
- A reference whose lookup failed is now "unverified" everywhere, with "a source did not answer". Before, some places showed an error or "not found".
- Flagged references are called "Likely hallucinated".
- The CSV and JSONL exports of a check have three more columns: `unverified_kind`, `unverified_reason` and `notes`.
- A check that stopped early says so and shows no citation health score.

**Fixes**
- **A source that did not answer is asked again.** The shared library used to store a timed-out lookup as the result, so later checks and **Re-verify** repeated it, and it could replace an earlier good result.
- **Re-verify** keeps suggestions, the matched database and the source links.
- A venue such as `CoRR, abs/1409.0473` is shown in full, and DOI links from OpenAlex records are no longer doubled.

**Not measured**
- The accuracy of the claim check and of the dataset curator has not been measured. Both were tested with a stand-in for the language model, not with a real one. Read the quoted passage before you act on a result.
- The new interface was tested in Chromium only. Please report display problems in the desktop app, Safari or Firefox.

Glass effects use glisse by Kelvin Zhang (MIT). The design review method is adapted from unslop by Damir Sokolovsky (CC BY 4.0).

### v3.4.19 · desktop v0.11.18 — clearer kinds of "not found", better citation titles, two optional sources

**New**
- **Kinds of "not found"**: personal communications, unpublished data, data on file and approval letters are marked "Not a public work"; they are not searched and not flagged. A citation with a language marker, a publisher and city, or a report number is marked "Indexing unlikely" when no source has it, and stays a candidate for review. See `docs/REFERENCE-KINDS.md`.
- **Optional sources**: Europe PMC and Open Library, off by default. Turn them on with `--extra-sources`, in the research form, or in Settings > General.
- **PubMed reference lists**: `--structured-sources pubmed` reads the reference list in an article's PubMed record. `all` now includes it; the default is unchanged.
- **Possible merged deposit**: a warning when the DOI and the title of a deposited reference belong to two different works. Check the printed article.

**Fixes**
- **Better titles from citation strings**: author lists, group names, quoted words and journal names are no longer taken as the title in Vancouver-style citations. When no title can be read, the title stays empty and the DOI is still looked up.
- **Title repair from the DOI record**: a badly parsed title is read from the record of the cited DOI when the citation text contains that title together with a listed author and the year. The reference shows a note, and authors, year and venue are still checked.
- **Translated titles** can match in PubMed by first author, journal, year, volume and first page.
- **Fewer failed lookups**: cited DOIs are fetched from Crossref in batches, one malformed DOI no longer fails a whole OpenAlex batch, and requests keep to Crossref's published limits.
- **Release tags**: each `v*` tag from v3.4.5 on points at the commit of its release. The tags v3.3.0 to v3.4.4 cannot be moved; see [Install](../README.md#install).

**Changed**
- **Research export schema 6**: new outcomes and columns. `n_not_found` no longer includes the two new outcomes, so rates are not directly comparable with older exports; use `not_found_or_not_indexed` in the summary.
- Verification logic version 15, so cached verdicts are checked again once.

### v3.4.17 · desktop v0.11.17 — `--structured-sources` follows the order given

**Fixes**
- **The order in `--structured-sources` now counts**: sources are tried in the order given, and the first with a reference list is used. So `crossref,jats` now prefers a Crossref deposit and uses PMC only when there is none. Before, PMC JATS was always tried first whatever the order, while the manifest recorded the order as given. The default (`jats,crossref`) is unchanged.

### v3.4.16 · desktop v0.11.16 — journal names checked against NLM's catalogue

**Fixes**
- **Fewer false venue warnings for medical journals**: journal names are now also compared through NLM's catalogue of about 38,000 journals (title, MEDLINE and ISO abbreviations, shipped with the app). A citation that names the journal by its abbreviation or by a shorter form of its title, such as `BMJ` for `BMJ (Clinical research ed.)`, `Lancet` for `The Lancet` or `N Engl J Med` for `The New England journal of medicine`, no longer gets a venue warning. Such a candidate is also no longer rejected as a different work. Different journals, such as `JAMA` and `JAMA Surgery`, are still reported.
- Verification logic version 14, so cached verdicts are checked again once.

### v3.4.15 · desktop v0.11.15 — what each source was asked, the closest miss, and a stratified validation sampler

**New**
- **`source_queries`**: the research export records, for each reference, every query sent to each source (Crossref, OpenAlex, Semantic Scholar, PubMed, DBLP) and how many records came back, for example `pubmed/esearch: … -> 0`. An audit can then confirm that a negative answer really searched for the work.
- **Near-miss diagnostics**: for unmatched references, `near_miss_*` columns name the closest record any source returned and list which fields agree or conflict with the citation (title, first author, year, venue, volume, pages). This separates a garbled citation of a real work from one that mixes details of several works, and from one where nothing similar exists.
- **Validation sampler with more strata**:
  - `--validation-strata` adds `indeterminate` and `metadata_discrepancy` strata to `flagged` and `unflagged_verified`, with optional counts per stratum.
  - `--validation-by COLUMN` splits each stratum into cells, for example by period, and records each item's inclusion probability.
  - `--validation-mask-citing-paper` hides the citing paper from raters.
  - Scoring reports the non-locatable share per stratum and per cell, with a stratified population estimate.
  - Every population estimate now also gives bounds with unsure ratings counted as existing and as non-locatable, and says how unsure ratings are handled.
  - In the web UI and desktop app, these are new fields under **Make validation sheet**.
  - The default sample is unchanged.
- The new export columns are descriptive and do not change any outcome or verdict. Export schema 5.

### v3.4.14 · desktop v0.11.14 — what is at the cited page, and targeted retries

**New**
- **Occupied-locator check**: for each `not_found` reference that cites a journal, a volume and a page, the research export records what is actually published there. It asks PubMed, then Crossref, including articles whose page range contains the cited page. `locator_check` is `occupied`, `free`, `failed` or `not_applicable`, and the article found is given by title, DOI and title similarity. `locator_query` records the queries sent, so a result can be audited. Supplement pages and e-locators are `not_applicable`. A plausible title whose page belongs to another article is a strong sign of a fabricated or mixed-up citation. A free locator points instead to an unindexed work. The check never changes an outcome or verdict.
- **`--retry-sources NAMES`**: limits `--retry-indeterminate` to references where one of these sources failed, for example `semantic_scholar`. In the web UI and desktop app, fill in **Only where these sources failed** under **Retry indeterminate references** (new runs and resume).
- **New export columns** (schema 4):
  - `ref_volume` and `ref_first_page`;
  - `ref_doi_source`: whether the DOI was in the citation, asserted by the publisher or by Crossref matching, or found by RefChecker;
  - `pre_indexing_era`: a cited year before 1966, where a database negative is weak evidence.

### v3.4.13 · desktop v0.11.13 — fewer unindexed works counted as academic papers

**Fixes**
- **`reference_type` recognises more kinds of work that indexes do not hold**, so they leave the academic-like denominator (`academic_like`):
  - book chapters cited by chapter number or with a Vancouver imprint (`Boston: Little, Brown; 1983`);
  - meeting abstracts cited by meeting name (`RSNA Scientific Assembly`), the RSNA programme issue (`221(P):512`), supplement A-pages (`62(Suppl 1):1234A`), numbered abstract locators (`ehz745.0123`) or a trailing `Abstract.`;
  - reports and guidance from public-health bodies (CDC, NICE, AHRQ, WHO);
  - court opinions;
  - statistical software (R, SAS, Stata, SPSS).
- Journal articles keep the `paper` type. This includes articles that public bodies publish in indexed journals, journals whose title contains "Suppl", and methods or conferences that share a name with these cues, such as NICE or the ACL Annual Meeting. Typing is descriptive only, so outcomes and verdicts do not change and the verification logic version stays 13.

### v3.4.12 · desktop v0.11.12 — retry passes skip sources that refuse scripted requests

**Fixes**
- **`--retry-indeterminate` no longer re-queries references that only a bot-checking source failed on**: when DBLP (or another source) answers with a bot-check page instead of JSON (`failed(non_json_response)`), the pass asks it once at the start. If it still refuses, the references whose only failed answer is from that source are kept as they are, instead of being re-verified one by one for the same answer. The pass prints how many it kept, and the manifest records them. References with another failed answer, such as a rate-limited Semantic Scholar lookup, are still re-verified, and verdicts are unchanged.

### v3.4.11 · desktop v0.11.11 — errata recognised by type or title

**Fixes**
- **Errata are recognised when Crossref calls them articles**: an OpenAlex type of `erratum` (or another reference-free type) now counts even when Crossref registers the item as `journal-article`. A title that starts `Erratum`, `Corrigendum`, `Correction:` or `Correction to` (or is just `Correction`) also gives `no_references_expected:`. Titles such as "Correction of scoliosis…" are not affected.

### v3.4.10 · desktop v0.11.10 — more reference-free items recognised

**Fixes**
- **`no_references_expected` covers more page patterns**: two-page supplement abstracts (`S90-S91`), front-matter pages (`A4-A8`) and a printed page with an online e-page (`2051-2051.e1`) are now recognised as items that normally have no reference list. Lone numbers, `e45`, abbreviated ranges and longer supplement articles are still not counted.

### v3.4.9 · desktop v0.11.9 — visible, resumable `--retry-indeterminate`

**Fixes**
- **`--retry-indeterminate` shows progress**: the pass printed nothing between its first and last line, so on a large export it looked hung. It now prints a progress line with an ETA at most every 15 s, and the web UI and desktop app show a second progress bar for it.
- **A stopped retry pass keeps its work**: results are saved about every two minutes instead of only at the end. If the pass is stopped or killed, running it again finishes the remaining references.

### v3.4.8 · desktop v0.11.8 — retry only the papers that can recover

**New**
- **`--retry-failed transient`**: on resume, re-runs only papers whose reference list could not be fetched because a source was rate-limited or unreachable (`rate_limited:` / `source_unavailable:`). Papers with no reference list keep their rows, since they would fail again. Plain `--retry-failed` still re-runs every failed paper. In the web UI and desktop app, it is the new **Only rate-limited or unreachable sources** option under **Retry failed papers**, for new runs and on resume.

### v3.4.7 · desktop v0.11.7 — clearer reasons when a paper's reference list is missing

**Fixes**
- **Throttling is reported as throttling**: when fetching a paper's reference list fails because every attempt got HTTP 429, `failure_reason` now starts `rate_limited:` instead of `source_unavailable:`. Both are failed papers that `--retry-failed` picks up.
- **Items that normally have no references say so**: an erratum, retraction, or one-page supplement abstract (`S12`) with no reference list now gets `no_references_expected:` instead of `no_structured_references:`.
- **No misleading LLM/GROBID hint for identifiers**: a DOI, PMID or PMCID whose sources hold no reference list no longer suggests configuring an LLM provider or GROBID, which only help parse documents.
- **A killed research session keeps its counts**: the manifest is now refreshed about once a minute while a run is going. Before, only a clean exit wrote a session's papers and API calls, so a session ended by a container kill showed 0 papers processed. On resume, an aborted session's count is also filled in from the checkpoint, which repairs manifests from older versions too.
- **Local database downloads (from upstream 3.1.21)**: incremental Semantic Scholar shards are staged and interrupted downloads retried; a failed manual refresh is reported as failed.

### v3.4.6 · desktop v0.11.6 — correct progress after resuming a research run

**Fixes**
- **Resumed research runs count papers correctly**: after a run is stopped and resumed, the progress line (CLI) and the live progress (app) counted papers without references as failed, and dropped them and the earlier references from `no_refs` and `refs`. Each counter is now restored from the run's own paper rows. The export files were always correct; only the live counters were wrong.
- **The ETA no longer starts wildly high**: the time left is measured from the session's first finished paper, so the start-up of a new or resumed session no longer makes it read like days. No ETA is shown until the rate is known.

### v3.4.5 · desktop v0.11.5 — choosing a model in Settings works again

**Fixes**
- **Choosing a model from the list no longer closes Settings**: in **Settings → LLM**, editing a configuration and picking a model (for example `claude-fable-5-2`) from the fetched list closed the whole Settings window, and the model was not changed. Picking an item now keeps Settings open and sets the model. The same fix covers every menu that closes on an outside click (help, accounts, teams, user menu, export menus, reference-card popovers).
- **Top-bar buttons have a proper hover state**: the GitHub, help, accounts and admin icons (and the team and user menus) show a rounded highlight on hover and a focus ring for keyboard users, in light and dark themes, instead of a tight square box around the bare icon.
- **The pip package ships the current web interface**: the wheel served a stale copy of the interface that was committed to the repository. `build.sh` (and the release workflow) now build the interface from source for every release, and the built copy is no longer committed. The desktop app and Docker image always built it from source and were not affected.
- **No placeholder watermark detectors**: the disabled "Not available" checkboxes for Google SynthID Detector, Anthropic and OpenAI are gone from Settings, reports and `--list-watermark-providers`. Only the check that can run (SynthID-Text with your own keys) is listed; the disclaimer still says which text cannot be checked.

### v3.4.4 · desktop v0.11.4 — structured sources ride out short outages

- **Fewer papers fail on a short outage**: fetching a paper's reference list from Crossref, OpenAlex or PubMed Central now tries up to 6 times, waiting as the server asks (`Retry-After`, up to 60 s) or backing off from 2 s with jitter. Before, three attempts over about seven seconds meant a brief burst of errors failed the whole paper as `source_unavailable`. Set `REFCHECKER_SOURCE_MAX_ATTEMPTS` to change the number of attempts.
- **Clearer failure reasons**: a paper that still fails says which host failed and how (`HTTP 503`, `timeout`, `network error`) and after how many attempts.

### v3.4.3 · desktop v0.11.3 — Semantic Scholar pauses no longer stall other sources

- **A Semantic Scholar pause holds back Semantic Scholar only**: after a 429, references keep being checked against Crossref, OpenAlex, PubMed, arXiv and the other sources. While Semantic Scholar is paused, a reference that another source verifies records Semantic Scholar as `skipped(rate_limit_pause)` instead of waiting; one that no other source verifies still waits for Semantic Scholar and retries as before. In large research audits a few 429s no longer stall every worker, and far fewer Semantic Scholar requests are made.
- **No Semantic Scholar enrichment during a pause**: the extra Semantic Scholar lookups made for a reference that is already verified (the Semantic Scholar link of an arXiv preprint, the top-up of a sparse record, the display enrichment in the app and CLI reports) are not sent while Semantic Scholar is paused. No research export column depends on them.
- Verification logic version 13: during a pause, a reference that Semantic Scholar and another source both hold can be decided by the other source's record. Cached results in the app are re-checked once.

**Fixes**
- A Semantic Scholar request already waiting for its turn when a 429 arrived was sent inside the pause, drawing another 429. It now waits for the end of the pause.
- A rejected `--s2-rps` or `--s2-max-attempts` value no longer leaves the other setting half-changed.

### v3.4.2 · desktop v0.11.2 — Semantic Scholar pacing, retrying indeterminate references

- **Semantic Scholar is paced and retried**: every thread, and the batch lookup, share one Semantic Scholar rate (`--s2-rps`, default 1 request per second with an API key and 0.5 without; also in the research form). A 429, a server error or a timeout is retried, honouring `Retry-After` or backing off exponentially, up to 6 attempts (`--s2-max-attempts`). In large research audits far fewer references end up `indeterminate` because Semantic Scholar was throttled.
- **Retry indeterminate references**: `--retry-indeterminate` (a checkbox in the research form and in **Resume**) re-checks only the references a source could not answer for, in a stopped or finished run, and rewrites the CSV, JSONL, paper rows and summary consistently. The manifest session records how many recovered.
- Each manifest session records the `tool_version` and `git_sha` that ran it.

**Fixes**
- DBLP answering with a bot-check page instead of JSON is reported as `dblp:failed(non_json_response)` and DBLP is paused for a few minutes, instead of erroring on every reference.
- DBLP is not asked about references clearly outside computing (biomedical and clinical works): `dblp:not_applicable(non_cs_venue)`.
- Cached results are re-checked once, so these fixes reach references checked before.

### v3.4.1 · desktop v0.11.1 — PubMed, source answers, reference types

- **PubMed as a source**: references are also checked against PubMed (NCBI E-utilities), so MEDLINE articles without a DOI or missing from the other indexes can be verified. Set `NCBI_API_KEY` for a higher rate limit.
- **Which sources said what**: research exports have a `source_answers` column with each source's answer for every reference (matched, negative, failed with the reason, not applicable or skipped), and `n_sources_negative` now counts only sources that were asked and answered. `--not-found-sources` (also in the research form) chooses which sources count toward `--not-found-min-sources`; DBLP, ACL Anthology and proceedings indexes say little about biomedical work. Export schema version 3.
- **Reference types**: meeting abstracts, guidelines and consensus statements, instructions for use, regulatory documents, trial registrations, books and web pages get their own `reference_type`. The type never changes a verdict.
- Installed builds record the commit they were built from, so the research manifest's `git_sha` is filled in outside a git checkout.

**Fixes**
- Lookups that fail (rate limits, timeouts, server errors) in DataCite, DBLP, ACL Anthology and the proceedings and report indexes are reported as failures, not as "not found". ACL Anthology, whose search page is now built in the browser, is reported as skipped instead of answering "not found" for every reference.
- Cached results in the app are re-checked once, so PubMed and the corrected source counts reach references checked before.

### v3.4.0 · desktop v0.11.0 — research mode and benchmark in the web UI and desktop app

- **Research export in the app**: in **Bulk**, tick **Research export** to audit a list of papers (paste identifiers or upload a CSV/TXT list). It has the same options as the command line — deterministic no-LLM mode, structured sources, sampling with a stratify column and seed, retrying failed papers — and shows live progress. Stop a run at any time and resume it later; finished papers are kept.
- **Download every file**: references (CSV and JSONL), papers, summary (JSON and CSV) and the manifest, from the new **Research & Benchmark** panel in the sidebar.
- **Check flags by hand**: make a blinded validation sheet from a finished run, then upload the completed rater sheets to see flag precision and the false-omission rate with 95% intervals, and Cohen's or Fleiss' kappa. Flags are candidates for manual review, not findings.
- **Benchmark in the app**: upload a labelled CSV/JSONL/JSON file, check or change the detected label, text and group columns, run it with live progress, and see the confusion matrix, precision, recall and false-positive rate for each rule and each group. Download the results and summary.
- Everyone can use both, with their own API keys. On a shared server, runs and their files are visible only to the person who started them, and the optional contact e-mail and NCBI key are used for that run only and never saved.
- The app, the command line and bulk runs use the same code, so the same papers and settings give the same results.

**Fixes**
- References that publishers deposit without an article title (only author, year, journal and DOI) are now checked by their DOI. Before, the journal name could be taken as the title and reported as a wrong title, and a DOI that does not exist could be matched to another paper by the same author.
- Surnames with particles or several words ("von Rossum", "Ruiz Santiago"), accents ("Luscher" for "Lüscher") or hyphens no longer produce author errors.
- Abbreviated journal names ("Br J Surg", "Ann NY Acad Sci", "Spine (Phila Pa 1976)") are recognised as the same journal, and journals that only share a prefix ("Ann Surg" and "Ann Surg Oncol", "JAMA" and "JAMA Surg") are no longer treated as the same.
- A match that disagrees with the citation on title, first author and journal at once is no longer accepted as the cited work.
- Title differences that are only spelling (colour/color), case or symbols are marked as minor; research exports list them in a `minor_error_codes` column.
- Papers given by DOI, PubMed or PMC id link to their own page in reports.
- Desktop copies older than 0.10.0 see new updates again.
- Cached results in the app are re-checked once, so these fixes reach references checked before.

### v3.3.2 · desktop v0.10.1 — local crash reports

- **Local crash reports**: when the app, web UI, CLI or a bulk run crashes, a redacted report (no API keys, emails, home folder or paper contents) is saved on your computer — never sent. See them in **Settings → Crash reports** or with `--crash-reports`, and file one on GitHub with a single click after reviewing it. Opt out with `REFCHECKER_NO_CRASH_REPORTS=1`.

### v3.3.0 · desktop v0.10.0 — accuracy, research-scale checking, update notices

**More accurate verification (CLI, web, desktop and bulk alike)**
- Fewer false errors on real references: errata, book reviews and reshuffled titles are no longer accepted as the cited work; a source that failed or rate-limited is reported as *could not check*, never *not found*; a blocked web page is no longer counted as verified.
- Names, venues and years are compared more carefully: glued or ALL-CAPS names, HTML entities and broken characters, "Chris" vs "Christopher M.", group authors, NAACL-HLT/EMNLP/PNAS variants.
- **New severity rules:** a year in the future, or citing the wrong journal/conference (same kind of venue), is now an **error**; a one-year gap is accepted from every source; preprint vs published and conference vs journal version stay warnings.
- A DOI that belongs to a different paper, or does not exist, is now reported.
- Raw citation strings and bibliographies are parsed without an LLM far more reliably (title found for 98% of HALLMARK citations, up from 42%).

**Research at scale**
- `academic-refchecker` research mode for large paper lists: resumable runs, per-source traces, three-state outcomes (verified / not found / could not check), documented exit codes, CSV/JSONL exports.
- `--benchmark` scores RefChecker against a labelled reference file (precision, recall, false-positive rate with confidence intervals).

**AI-text detection**
- Current model lists fetched live from each provider (`--list-models`), newer detectors, add any Hugging Face detector by id, calibrate on your own human-written text.
- Optional SynthID-Text watermark check with your own keys, and PDF provenance metadata (both advisory).

**Everything else**
- **Update banner**: the app, web UI and CLI tell you when a new release is out and show these notes. The desktop app no longer installs updates silently.
- Send corrected references to Zotero / EndNote / Mendeley (RIS export), BibTeX month/page fixes, report and UI consistency fixes.

### Earlier releases

- **v0.9.22** — **Article-tools layout + "sometimes missing" fixes.** The four on-demand article tools (**Retractions · Gap-finder · Citation-numbering · Chat & Summarize**) now sit in a tidy **2×2 button grid**; clicking one opens its details **full-width directly below** (one at a time — the buttons never shift). **Fix: the native document viewer no longer comes up empty** for pasted text / `.bib` / `.bbl` sources (the extracted text is now served). **Fix: inline "cited in…" contexts no longer silently vanish** on a re-check — when references load from cache the manuscript body is re-read so citation contexts (and AI detection) have text to work with. Settings: the **Accounts & Teams** label is left-aligned and the panel header shows the full name. *(The "Citation numbering — n/a · mixed citation styles" message is honest abstention, not a bug: flagging a genuinely mixed-style paper would be a false alarm.)*
- **v0.9.21** — **Progress + chips.** **Fix: the reference progress can no longer read past 100%** (`28/23 · 122%`, `59/43`) — `total_refs` is reconciled to the real reference count across the backend and the UI, so the bar always lands at 100%. The **"Filter by issue" chips** are aligned to the button design-system (one 8px radius, colour-only hover/selected, proper toggle semantics). *(Release builds are now pinned via a committed `Cargo.lock` so a drifting Rust dependency can't break a desktop build.)*
- **v0.9.20** — **Reliability + polish.** **Fix (P0): checks no longer get stuck `in_progress` forever** — a reconciler finalizes orphaned checks (e.g. after a restart or a hung detection) on startup *and* on demand, and AI detection is now hard-bounded so it always returns. **AI-generated-text result no longer gets trapped** behind a stuck finalization. The **Share card/video counts now match the results bar exactly** (errors are no longer double-counted with hallucinations). **Author matching** handles Brazilian/Iberian names where the cited surname is a middle compound (`de Oliveira SD` ↔ `Danilo de Oliveira Silva`). Each reference gets a **Funding** button (opens the funder/grant data, like Abstract). The walkthrough **video shows only in the Share popup** (not the stats summary), and the **accounts/sign-in text is left-aligned**.
- **v0.9.19** — **Multi-detector AI detection**: install and run any mix of the best open-source detectors (desklib · SuperAnnotate · e5-small-LoRA · MAGE; heavy zero-shot ones listed as opt-in), compare their scores **side-by-side** with per-sentence agreement, and **export exactly the detectors you tick** — plus CLI `--detectors` / `--list-detectors`. **In-PDF navigation**: clicking an inline citation jumps to the entry **inside the PDF**, whole-sentence highlights, **Cmd/Ctrl+F find** in every native viewer, pinch-zoom in the context overlay. **Teams**: share checks with your team and work the same batch together; enabling accounts applies **without a restart**. **Add-to-list** rejects duplicates, commits the **renumbered** reference list, and renders tracked was→should-be changes into the PDF. **Live token + $ meter** across every LLM flow; **one canonical count** across badge / report / export; the share video uses **real per-article numbers** and the stats page gets its own. Chat and Summarize choose **separate models**; per-reference chat grounds in the **fetched full text** when open access allows (honest TL;DR fallback). Plus: AS-CITED corrections carry the **verified DOI**, suggested papers gain **verification + provenance** links, "et al." expands to the full author list, ORCID iD + link in the author card, alphabetic numbering schemes, unified buttons with **no click-jump**, and a full **CLI parity / feature-matrix** docs pass.
- **v0.9.18** — A working **email-support** link; **Retraction / Gap-finder / Citation-numbering** are now **per-article** in a batch (no more cross-leak); the **walkthrough** is gone from the stats page and the video plays **once in the share banner**; **"Unknown mismatch" fixed** (accented venues/authors — "Bengio" vs "Béngio" — are no longer flagged as spurious mismatches); **clickable DOIs** in the library graph; author hover gains **Semantic Scholar / Google Scholar** logo links, a **per-reference Chat** button, and a **per-card Remove** from the library.
- **v0.9.17** — **Enable accounts & Teams from inside the app** — Settings now has a real form: flip on multi-user mode, paste your Google / GitHub / Microsoft OAuth credentials, and **Apply** — the app saves them, relaunches, and the sign-in screen + Teams light up. No more hand-editing a `.env` or restarting the server by hand. Single-user stays the default; secrets are stored locally (write-only, never echoed back).
- **v0.9.16** — Discovery modes reworked to **References / Citations / Both** — find papers that share your **references**, share your **citations** (co-cited), or both, on real OpenAlex data. A **"Chat about this reference"** button (grounded on that reference). The author hover card now shows **h-index** + citation count. Adding a suggested reference shows a clear **before→after renumber diff** (`[5] → [6]`, accent-highlighted).
- **v0.9.15** — **Export reports restyled** to match the app (HTML/PDF/Markdown/Word — dark + light, green accent, status colours, Mac-native type) with a governing `docs/design.md`. **Sign-in & Teams** surfaced in the app (Settings/header) so accounts + team editing are reachable. Journal-name hover now shows a **single** popover. The per-check **walkthrough** is wired into the article stats.
- **v0.9.14** — **Native "view in document"**: the flagged-passages / AI-detection viewer now renders the **real PDF** (pdf.js) with **colour-coded** status highlights and **click-to-jump-to-reference** back-links; sources that aren't already a PDF (pasted text, `.tex`, `.bib`, `.txt`) are **converted to a self-contained PDF** so they render the same way (graceful text fallback). PDF viewer defaults to **fit-width** (no longer over-zoomed) with **trackpad pinch-zoom**. **Explore graph** no longer renders empty/collapsed — it builds reactively with a readable spread layout. **Per-AI-sentence "View in document"** buttons. Redundant "Published" badge removed; **Full link** + **Funding** added. **Enrichment** now cross-fills from all sources so references show maximum info.
- **v0.9.13** — **Fix (P0):** **Re-verify / Suggest-alternative / Remove no longer blank the whole page** (a rules-of-hooks crash, React #310) — plus an app-wide **error boundary** so any render error shows a recoverable screen instead of a blank window. The **retraction check** button stays clickable (turns **green** when clean) and re-runs on click; **info-only badges** (Published, Topics) no longer look clickable; the **author hover** card scrolls when long; the **scroll-to-top** button no longer overlaps content. **Teams** gain an **activity log** (who created the team, added/removed which member, who left) · the **radial library graph** shows full **article info on hover** · calmer **3D graph glow** · **bug reports** open the **upstream** repo · reliable **email support**.
- **v0.9.12** — **Fix:** **batch checks** failed with a 500 (`'BatchUrlsRequest' object has no attribute 'semantic_scholar_api_key'`) — the batch request model now carries the full per-check config (LLM · hallucination · Semantic Scholar · AI-detection · detection-mode), matching single checks. Plus a **fully legible, colored CLI banner** — the `REFCHECKER` wordmark renders as renderer-independent pixels (no font dependency, no text overlap), and colour now follows the **actual output stream (stderr)**, so the gradient stays even when stdout is piped (e.g. `--report-format json > out.json`).
- **v0.9.11** — A **bolder, more legible CLI banner** — the `REFCHECKER` wordmark now uses solid 2-cell-wide strokes instead of thin scattered blocks.
- **v0.9.10** — Fix: the Chat/Summarize **abstract-fallback** crashed on Python 3.11 (a mid-pattern inline-regex flag — `re.error: global flags not at the start`); CI is green across the full Python-3.11 suite again.
- **v0.9.9** — Hardening: the **Published** badge now renders the backend's real human date (and a **Topics** badge from OpenAlex fields-of-study + a live **Checking/Pending** status pill); **Chat & Summarize** shows an honest "configure a model in Settings" empty-state; **Teams** gains remove-member / leave-team and a hardened presence roster. +26 frontend + several backend tests.
- **v0.9.8** — **Similar → "Cites & Refs" (and Both)** mode (real OpenAlex `referenced_works` + `cites:`) · **Chat-with-PDF + Summarize**, grounded in the article text with a per-feature model selector and honest abstain when no text · **Teams** (create / members) + **realtime shared-batch presence** · **ResearchRabbit-style Explore graph** · **journal-name hover** (OpenAlex `/sources` metadata + DOAJ author-guidelines link) · author **h-index / ORCID** backfill for non-Semantic-Scholar authors · inline **ordering-consistency** check (alphabetical vs order-of-appearance). CI: Tauri-bundle retry to ride out GitHub-CDN 504s.
- **v0.9.6** — **"Additional Info" bar** under each reference (Abstract · Claim/TL;DR · Preprint · open-access **Full text** · **Add to Library**) · **Support menu** in the header (email + open a GitHub issue) · **Mac-native** system-font design tokens · author hover gains a **Google Scholar** link and is **scrollable** · fixes the **"Did you miss these" 404** (stale bundled frontend regenerated).
- **v0.9.3–v0.9.5** — Fixes: **all share/export 500s** (live-breaking) · the **suggested correction** now includes the year/venue the warnings name · **"Checking for hallucination" no longer hangs** · the two summary badges reconcile. Features: **inline-citation numbering checker** (gaps / out-of-order / duplicates / undefined / uncited, scheme-aware, adversarially hardened) with a badge · **Add to references** with a before/after renumber **doc-diff** preview · per-reference enrichment (**abstract · TL;DR · OA-PDF · preprint**) · **view-in-document** opens zoomed + scroll-centered on the cited sentence with a status-coloured pulse and a two-way reference↔document link · radial-graph **edge-pinning** + an **Obsidian-style 3D graph** (bloom, click-to-spotlight, flow particles).
- **v0.8.1** — Fixes: **Share → Download HTML** now produces a complete report (was 500 / empty references); **AI detection no longer skipped** for some papers in bulk; author-matching tolerates **surname typos** (`Guruprasad`↔`Guruprashad`) and a **small omission** in an otherwise-correct author list; the **session token/$ meter** no longer resets mid-run. UX: PDF viewer **zoom moved to the side** + **⌘F / Ctrl+F find**; the Share dialog shows an **in-page results animation** while building the report (the downloadable-video button was removed) and the **Share button** is now a prominent action.
- **v0.8.0** — **Modern CLI banner** (block-pixel `REFCHECKER` wordmark, gradient, grouped command / environment / help panels); the AI-detection panel and **Top AI / Human sentences** are now **collapsible**; refreshed README with animated SVGs.
- **v0.7.99** — **Detection run-mode**: run **references only**, **AI detection only**, or **both**. In-app **citation** of the local detection model (desklib, Hugging Face). Animated README banners.
- **v0.7.98** — **AI-detection visualizations** (confidence donut, AI/Mixed/Human pills, page-by-page bands, Top AI/Human sentences) · **Share this document** (self-contained HTML, publish link, video) · **3D Seen-References library graph** · document-viewer **zoom + find** · richer **author hover** cards · inline-**cited ✓ badge** · title-typo & "unknown mismatch" fixes.
- **v0.7.96** — Upstream sync with [markrussinovich/refchecker](https://github.com/markrussinovich/refchecker) · sidebar **expand/collapse-all** for batches.

---

Back to the [project README](../README.md) · more guides in [docs/README.md](README.md).
