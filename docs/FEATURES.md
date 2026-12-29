# RefChecker — Feature Guide & Access-Method Matrix

RefChecker ships in **four access methods** that share **one** verification engine
(`backend.refchecker_wrapper.ProgressRefChecker`):

- **Web UI** — the React SPA served by the FastAPI backend (`refchecker-webui`).
- **Desktop (Tauri)** — the same SPA + backend bundled as a native macOS / Windows /
  Linux app (the backend runs as a PyInstaller sidecar).
- **CLI** — `academic-refchecker` (the standalone batch/report CLI) and
  `refchecker-webui check` (the single-paper, web-parity checker).
- **API** — the FastAPI HTTP endpoints the Web UI itself calls.

This guide is the canonical, code-verified description of every capability and
where it is available. The CLI column lists the **exact flag**, matching
`refchecker-webui check --help` (run it for the authoritative list). Interactive
UI surfaces (in-app viewers, graphs, share video, author/journal hovers) are
**web/desktop-only** and are documented as such — the CLI never claims them.

> **Honesty first.** RefChecker does **not fabricate**. Every author, paper, DOI,
> and count shown comes from a real resolved source; a check **abstains** (no badge)
> rather than emit a wrong verdict. AI-generated-text detection is **opt-in and
> advisory only** — never proof of misconduct. All surfaces run **single-user/local
> by default**; accounts, Teams, and presence light up only when you explicitly
> enable multi-user mode (see [MULTIUSER.md](MULTIUSER.md)).

---

## Feature matrix

Legend: ✅ available · — not applicable to that surface · 🌐 needs a hosted/multi-user server.

| Capability | Web | Desktop | CLI | API | Notes |
|---|:---:|:---:|:---:|:---:|---|
| Reference verification (S2 / OpenAlex / CrossRef / DBLP / ACL) | ✅ | ✅ | ✅ | ✅ | Core engine; identical results across surfaces |
| What stands at the cited page and DOI of an unmatched reference | ✅ note on the card | ✅ | ✅ note | ✅ `reference_notes` | A remark, never a verdict; also in bulk, exports and the research export. See [below](#cited-page-and-doi) |
| LLM extraction (Anthropic / OpenAI / Google / Azure / vLLM) | ✅ | ✅ | ✅ `--llm-provider` | ✅ | `--no-llm` for regex/structural only |
| Live model list (query the provider for its current models) | ✅ | ✅ | ✅ `--list-models [PROVIDER]` | ✅ `POST /api/llm-configs/models` | Any model id can still be typed; a built-in list is shown, and labelled, only when the provider cannot be queried |
| Hallucination detection (deep web search) | ✅ | ✅ | ✅ `--check-hallucinations` | ✅ | Needs a web-search-capable provider |
| Inline-citation numbering / ordering check | ✅ | ✅ | ✅ `--check-citation-order` | ✅ | Scheme-aware; **abstains** when unclear |
| Notices: retractions, concerns, corrections, journal version of preprints | ✅ | ✅ | ✅ `--check-retractions` (single and bulk) | ✅ | Crossref with Retraction Watch, OpenAlex, arXiv |
| Gap-finder / co-citation suggestions | ✅ | ✅ | ✅ `--suggest-missing` | ✅ | OpenAlex-resolved real works only |
| Cross-source enrichment (counts / abstract / claim-TL;DR / funding / author metrics incl. ORCID · h-index) | ✅ | ✅ | ✅ on by default (`--no-enrich`) | ✅ | Mirrors the web/API default |
| Add-to-reference-list (dedup + renumbered list + tracked PDF diff) | ✅ | ✅ | — | — | Interactive editing surface |
| Similar papers + "Cites & Refs" + common-works view | ✅ | ✅ | — | — | Interactive UI surface |
| Seen-library graphs (radial + Obsidian-style 3D) | ✅ | ✅ | — | — | Interactive UI surface |
| Native PDF viewers (find · in-PDF citation links · color coding · pinch-zoom) | ✅ | ✅ | — | — | Interactive UI surface |
| AI-generated-text detection (opt-in, advisory) | ✅ | ✅ | ✅ `--ai-detection {local,llm-judge,api}` + `--ai-detection-consent` | ✅ | Consent required; never proof of misconduct |
| AI marks & chatbot traces (opt-in, advisory) | ✅ | ✅ | ✅ `--chatbot-traces` · `--provenance-metadata` · `--openai-provenance` · `--watermark-profile` · `--list-watermark-providers` | ✅ | Leftover chatbot text, Content Credentials, OpenAI picture marks, own-key SynthID-Text; cannot read the text watermarks of Claude, ChatGPT or Gemini; "none found" ≠ human |
| Multi-detector compare (RAID-informed roster, checkbox export) | ✅ | ✅ | ✅ `--detectors key1,key2` · `--list-detectors` | ✅ | Per-detector scores shown honestly; no synthetic ensemble; uninstalled ⇒ abstains |
| Add a Hugging Face detector by id · search the Hub | ✅ | ✅ | ✅ `--add-detector hf:<repo>` · `--search-detectors` | ✅ | Never runs repo code; uncalibrated until calibrated |
| Detector calibration on known-human text | shows status | shows status | ✅ `--calibrate-detector KEY --human-text PATH` | ✅ | The corpus is a local folder, so calibration runs from the CLI |
| Per-reference chat (full-text grounded, TL;DR fallback) + Summarize | ✅ | ✅ | — | — | Separate model selection per feature |
| Share / export (HTML · Markdown · PDF · DOCX · RIS · video) | ✅ | ✅ | ✅ `refchecker-webui check --export FILE` · `--report-format ris` | — | The video is web and desktop only |
| Live token / $ telemetry per LLM flow | ✅ | ✅ | — | ✅ (per-request usage) | UI meter is web/desktop; usage returned by API |
| Structured machine-readable output | ✅ | ✅ | ✅ `--json` | ✅ (JSON) | CLI: progress→stderr, JSON→stdout |
| Bulk / batch checking | ✅ | ✅ | ✅ (`academic-refchecker --paper-list` / `--openreview`) | ✅ | See the README Bulk Checking section |
| Research export: per-reference rows, three-state outcome, run manifest, validation sample | ✅ Bulk → Research export | ✅ | ✅ `--research-export` (see [RESEARCH.md](RESEARCH.md)) | ✅ `POST /api/research/runs` | Same `research_cli` run sequence on every path; live progress, Stop/Resume within a paper, progress without findings (`--progress-only`), downloads |
| Validation sheets + rater scoring (Wilson 95% CI, false-omission rate, Cohen's/Fleiss' kappa) | ✅ Research & Benchmark panel | ✅ | ✅ `--validation-sample` · `--validation-score` | ✅ | Shared `refchecker.core.validation` |
| Benchmark against a labelled reference file | ✅ Research & Benchmark panel | ✅ | ✅ `--benchmark FILE` | ✅ `POST /api/benchmark/runs` | Shared `refchecker.core.benchmark`; column / label overrides in the UI |
| DOI / PMID / PMCID / OpenAlex inputs via structured reference lists | ✅ research export paper lists | ✅ | ✅ `--paper` / `--paper-list` | ✅ | Shared core (`refchecker.core.corpus`); server lists take identifiers/URLs, not local paths |
| Your own reference lists (CSV/TSV, one citation per row, with source and retrieval date) | ✅ research export upload | ✅ | ✅ `--paper` / `--paper-list` | ✅ | Shared core (`refchecker.core.reference_lists`); format in [RESEARCH.md](RESEARCH.md#your-own-reference-lists) |
| Local databases (offline / faster verification) | ✅ | ✅ | ✅ `--database-dir` / `--s2-db` / … | ✅ | Same resolver across surfaces |
| Accounts · Teams · realtime shared-batch presence | 🌐 | 🌐 | — | 🌐 | Opt-in multi-user; see [MULTIUSER.md](MULTIUSER.md) |
| Support menu (email + open a GitHub issue) | ✅ | ✅ | — | — | In-app header menu |
| Update notice with release notes | ✅ banner | ✅ banner + Update and restart | ✅ stderr line · `--check-update` | ✅ `GET /api/update` | Shared `refchecker.utils.update_check`; see [Update notifications](#update-notifications) |
| Local crash reports (redacted, never sent) | ✅ Settings → Crash reports | ✅ same + Rust panics / sidecar exits | ✅ stderr line · `--crash-reports` | ✅ `/api/crash-reports` | Shared `refchecker.utils.crash_report`; see [Crash reports](#crash-reports) |

---

## Per-feature guides

### Reference verification

The shared engine resolves every reference against **Semantic Scholar, OpenAlex,
CrossRef, DBLP, and ACL Anthology**, compares titles / authors / years / venues /
DOIs / arXiv IDs / URLs, and tolerates formatting variation. When verification is
inconclusive it abstains (`unverified`) rather than guess.

**A work listed twice.** Every listed entry is checked and counted, in the web
app, on the command line and in bulk runs. The later entry carries the note
"Same work as reference N, listed again", which is not counted as a warning. Two
entries with one title are the same work unless their DOI, first author, year
(more than one apart) or volume says otherwise. The research export names the first entry in
`repeats_ref_index`.

```bash
# Web-parity single-paper check (reuses ProgressRefChecker)
refchecker-webui check --paper 2406.01234
refchecker-webui check --paper ./paper.pdf --json

# Standalone batch/report CLI
academic-refchecker --paper 1706.03762
academic-refchecker --paper ./paper.pdf --llm-provider anthropic
```

### Cited page and DOI

When no source has a reference, RefChecker looks up what is published at the
cited journal, volume and page, and which work the cited DOI names. The finding is
one sentence under the reference, the same in the web app, the CLI, bulk runs
and exports:

```
❓ Could not verify: Barriers of the moon
ℹ️  Note: Page 300 of volume 12 belongs to another article: “Gadget calibration in imaginary wards” (pages 295-305, doi:10.5555/jem.12.295).
```

A second note names another article by the same first author in that journal and
volume, in case the citation mixed up two works. Both are hints to check by
hand. They do not change the status, the counts or the hallucination verdict. When
the evidence is not clear, for example because the authors overlap or page
numbers repeat in each issue, the note says so. Nothing is shown when nothing
was found. When no source answered in time, the note says which lookup is missing, and
the result is not reused for a later check. The rules and the export columns are in
[RESEARCH.md](RESEARCH.md#cited-page-and-doi).

### Hallucination detection

A deterministic pre-filter selects suspicious references, the configured
hallucination LLM runs a mandatory deep web search, and RefChecker re-verifies
against any LLM-found metadata before deciding error vs. likely fabrication.
Providers: **OpenAI, Anthropic, Google, Azure**.

```bash
refchecker-webui check --paper 2406.01234 --check-hallucinations \
    --llm-provider anthropic --llm-model claude-sonnet-4-6

# Separate hallucination provider/model
refchecker-webui check --paper ./paper.pdf --check-hallucinations \
    --hallucination-provider anthropic --hallucination-model claude-sonnet-4-6
```

### Inline-citation numbering / ordering check

Audits the body's inline-citation scheme (numeric vs. author-year) for gaps,
out-of-order, duplicates, undefined, and uncited references. It is scheme-aware
and **abstains** when the scheme is ambiguous.

```bash
refchecker-webui check --paper ./paper.pdf --check-citation-order --json
# JSON key: citation_order { scheme, abstained, badge, issues[] }
```

### Notices about cited works

`--check-retractions` (web: **Check for retractions**) looks up what was
published about each cited work since:

| Status | Meaning |
|---|---|
| `retracted`, `withdrawn` | A retraction (also a partial one), withdrawal or removal notice, or a record title marked `RETRACTED:`, `WITHDRAWN:` or `REMOVED:` |
| `concern` | An expression of concern |
| `corrected` | A correction, erratum or corrigendum |
| `title_differs` | There is a notice on the DOI, but the record has another title: check the DOI. Not counted as retracted |
| `clean` | Crossref answered, the record has the cited title, and it has no notice |
| `unknown` | No record, a record with another title and no notice, or a source did not answer (`lookup_failed` says which). Never shown as clean |
| `no_doi` | No DOI or arXiv id, cited or matched |

A work cited as a preprint is also reported when it has a journal version
(Crossref `is-preprint-of`, or the DOI on the arXiv record), with any notice on
that version. A reference that already says "retracted" is marked
`acknowledged`. A reinstatement cancels the notices before it.

Sources: Crossref, which includes [Retraction Watch](https://www.crossref.org/documentation/retrieve-metadata/retraction-watch/),
OpenAlex and arXiv, in batches. No key and no model are needed. A notice does not
change a reference's verification status, and "clean" does not prove that a work
was never corrected or retracted.

```bash
academic-refchecker --paper ./paper.pdf --check-retractions --retractions-output out/paper
academic-refchecker --paper-list papers.txt --check-retractions --retractions-output out/run
refchecker-webui check --paper ./refs.bib --check-retractions   # --json key: retractions
```

`--retractions-output PREFIX` writes `PREFIX.notices.csv` (one row per reference)
and `PREFIX.notices.jsonl` (one line per paper). In a web batch, run the check on
each paper; there is no batch button.

### Gap-finder / co-citation suggestions

Suggests frequently co-cited works that are **missing** from the bibliography,
resolved against real OpenAlex works (never fabricated).

```bash
refchecker-webui check --paper ./refs.bib --suggest-missing
# JSON key: suggestions { checked, analyzed, source, suggestions[], note }
```

### Cross-source enrichment & author metrics

Backfills per-reference counts, abstract, claim/TL;DR, open-access full-text,
preprint, funding, and **author metrics (citation counts, h-index, ORCID)** by
cross-filling from all sources. **On by default**, mirroring the web/API.

```bash
refchecker-webui check --paper 2406.01234            # enrichment ON
refchecker-webui check --paper 2406.01234 --no-enrich  # opt out
```

In the Web UI / Desktop, author and journal **hover cards** add affiliation,
paper/citation counts, h-index, ORCID, homepage, recent papers, and journal
author-guideline links (these hover surfaces are web/desktop-only).

### Add-to-reference-list (dedup · renumber · tracked PDF diff)

In the References / Corrections tabs you can **add** a suggested or similar work
to the bibliography. RefChecker **de-duplicates** against existing entries,
produces a **renumbered reference list**, and shows a **before→after renumber
diff** (e.g. `[5] → [6]`) over the document so you can see exactly what shifts.
This is an interactive editing surface — web/desktop only.

### Similar papers, "Cites & Refs" & common-works view

Three clearly-scoped discovery modes over **real OpenAlex** data:

- **References** — papers whose bibliographies overlap this paper's references.
- **Citations** — papers co-cited with this one.
- **Both** — combined.

Each candidate is rescored by per-candidate reference-overlap and can be expanded
to reveal **which shared works** drive the match (the common-works detail). Similar
candidates from Semantic Scholar / OpenAlex / your LLM are deduped
with source badges and **re-verified** before display. Web/desktop only.

### Seen-library graphs (radial + 3D)

Every verified reference is persisted to a global identity cache (DOI / arXiv /
normalized-title key). What it says about a reference comes from RefChecker's own
checks only; a reference that you add without one is listed as not checked. The library renders as a **radial graph** (clickable DOIs,
full article info on hover) and an **Obsidian-style 3D force-directed graph**
(node size = times seen, edges = shared authors / venue). Web/desktop only.

### Native PDF viewers (find · in-PDF links · color coding · pinch-zoom)

The in-app viewer renders the **real PDF** (pdf.js) with **status color-coded**
highlights, **click-to-jump** in-PDF citation links (reference ↔ document), an
in-document **find** bar (⌘F / Ctrl+F with match navigation), and **trackpad
pinch-zoom** (defaults to fit-width). Non-PDF sources (pasted text, `.tex`,
`.bib`, `.txt`) are converted to a self-contained PDF so they render the same
way, with a graceful text fallback. Web/desktop only.

### AI-generated-text detection (opt-in, advisory)

Optionally analyzes the article **body text** for AI-generated likelihood,
returning a low/medium/high band plus advisory flagged passages. **Opt-in and
advisory only** — it abstains on short or highly technical text, and is never a
basis for an accusation.

Engines: a **local model** (default `desklib/ai-text-detector`, DeBERTa-v3,
MIT — runs offline after a one-time runtime + model download; uncalibrated
detectors report at most "medium"), an **LLM judge**
(reuses your configured provider; hard-capped at "medium"), or an **external API**
(Pangram / GPTZero / Sapling / AssetFeed — key + explicit consent, your text is sent to a third party).

AssetFeed scores English text, with its overall score covering at most approximately
the first 3,000 words. Its credit-based USD cost is shown as unknown in usage totals.

```bash
# An installed local detector (still requires explicit consent)
academic-refchecker --paper ./paper.pdf \
    --ai-detection local --ai-detection-consent

# An outside service
academic-refchecker --paper ./paper.pdf --ai-detection api \
    --ai-detection-consent --ai-detection-service pangram \
    --ai-detection-key $PANGRAM_KEY
# JSON key: ai_detection { band, overall_score, backend_used, ... }
```

`refchecker-webui check` takes the same options, and `--paper-list` runs them on every paper of a list.

`--ai-detection` **requires** `--ai-detection-consent`; without it the CLI exits
with an error. The CLI never runs detection unless you opt in.

#### Multi-detector compare (RAID-leaderboard-informed roster)

You can install **one or more** open-source detectors and run them
**side-by-side** — each detector's verdict is shown on its own. There is **no
synthetic "ensemble truth"**: disagreement between detectors is signal, not noise
to hide. Detectors are **installed on demand** (never bundled), and an
**uninstalled detector abstains — it never reports a number**. Heavy Tier-2
metric/zero-shot detectors are listed for honesty but are **opt-in and not
runnable in this build** (real size / RAM warnings shown).

| Key | Model | Arch | Size | License | "High" threshold | Note |
|---|---|---|---|---|---|---|
| `desklib` *(default)* | [`desklib/ai-text-detector-v1.01`](https://huggingface.co/desklib/ai-text-detector-v1.01) | DeBERTa-v3-large | ~1.7 GB | MIT | none — uncalibrated | widely used open detector (Feb 2025) |
| `desklib-academic` | [`desklib/ai-text-detector-academic-v1.01`](https://huggingface.co/desklib/ai-text-detector-academic-v1.01) | DeBERTa-v3-large | ~1.7 GB | MIT | none — uncalibrated | variant tuned for academic prose |
| `tropa-mini` | [`wasitaigeneratedcom/tropa-mini-ai-text-detector`](https://huggingface.co/wasitaigeneratedcom/tropa-mini-ai-text-detector) | DeBERTa-v3-large, 4-class | ~1.7 GB | Apache-2.0 | 0.976 (model card, 0.5% FPR on the vendor's test set) | score = 1 − P(human) |
| `vanguard` | [`ShantanuT01/vanguard-ai-text-detector`](https://huggingface.co/ShantanuT01/vanguard-ai-text-detector) | ModernBERT-large | ~1.6 GB | MIT | none — uncalibrated | single sigmoid output |
| `tmr` | [`Oxidane/tmr-ai-text-detector`](https://huggingface.co/Oxidane/tmr-ai-text-detector) | RoBERTa-base | ~500 MB | MIT | none — uncalibrated | small, CPU-fast; trained on RAID |
| `modernbert-raid-mage` | [`GeorgeDrayson/modernbert-ai-detection-raid-mage`](https://huggingface.co/GeorgeDrayson/modernbert-ai-detection-raid-mage) | ModernBERT-base | ~600 MB | Apache-2.0 | none — uncalibrated | small, CPU-fast; scores can swing with passage length |
| `radar` *(legacy)* | [`TrustSafeAI/RADAR-Vicuna-7B`](https://huggingface.co/TrustSafeAI/RADAR-Vicuna-7B) | RoBERTa-large | ~1.4 GB | non-commercial | none — uncalibrated | adversarially trained (2023). Despite the name it is a classifier, not a 7B model |
| `superannotate` *(legacy)* | [`SuperAnnotate/ai-detector`](https://huggingface.co/SuperAnnotate/ai-detector) | RoBERTa-large | ~1.4 GB | research/eval | none — uncalibrated | 2024-era generators |
| `e5-small-lora` *(legacy)* | [`MayZhou/e5-small-lora-ai-generated-detector`](https://huggingface.co/MayZhou/e5-small-lora-ai-generated-detector) | e5-small + LoRA | ~130 MB | MIT | none — uncalibrated | tiny; 2024-era generators |
| `mage` *(legacy)* | [`yaful/MAGE`](https://huggingface.co/yaful/MAGE) | Longformer | ~570 MB | Apache-2.0 | none — uncalibrated | ACL 2024 |
| `binoculars` | paired causal LMs | metric zero-shot | ~14 GB | see models | — | **not runnable in this build** |
| `fast-detectgpt` | GPT-Neo-2.7B scorer | metric zero-shot | ~11 GB | see models | — | **not runnable in this build** |

Roster informed by the [RAID benchmark (ACL 2024)](https://github.com/liamdugan/raid)
([leaderboard](https://raid-bench.xyz/), [paper](https://arxiv.org/abs/2405.07940)).
In the Web UI / Desktop you install/remove each detector from **Settings → AI
Detection** (real size + license shown), run any subset, see per-detector scores
and per-sentence agreement, and **checkbox-export** only the detectors you select.

```bash
# List the roster (installed vs. available, sizes/tiers/licenses) — no paper needed
refchecker-webui check --list-detectors
refchecker-webui check --list-detectors --json   # machine-readable

# Run a subset side-by-side (only INSTALLED detectors run; the rest abstain)
refchecker-webui check --paper ./paper.pdf \
    --ai-detection local --ai-detection-consent \
    --detectors desklib,e5-small-lora
# Naming an unknown or not-installed detector exits with a clear
# "installed vs. available" error — never a fabricated number.
```

**Thresholds are honest.** A detector reports the **high** band only when it has a low-false-positive operating point: one stated on its model card, or one you measured yourself. Every other detector is **uncalibrated** — its band is capped at **medium** and it is labelled as such in the CLI, the reports and the UI. *Legacy* detectors were trained on older generators and are kept for comparison only.

**Calibrate on your own human text.** Point RefChecker at text you know is human-written (same field and era as the papers you check). It scores the corpus and stores the thresholds at 1% and 0.1% false-positive rate, with the corpus, date and model revision recorded; the 1% threshold becomes that detector's "high" cut. At least 100 documents (or text windows) are needed for the 1% figure and 1,000 for the 0.1% figure.

```bash
refchecker-webui check --calibrate-detector tmr --human-text ./human_papers/
refchecker-webui check --clear-calibration tmr
```

**Add any Hugging Face detector by id.** `hf:<repo_id>[@revision]` is accepted wherever a detector key is (`--detectors`, the API, bulk runs). The model is checked against the Hub first — it must be a `*ForSequenceClassification` model that loads **without running code from its repo**, and RefChecker must know which output class means "AI" (from the labels, or from `--ai-index`). License, gated status, size and last-modified date are shown. Added models are not reviewed by RefChecker and start out uncalibrated. Set `HF_TOKEN` for gated models.

```bash
refchecker-webui check --search-detectors "ai text detector"     # candidates, not endorsements
refchecker-webui check --add-detector hf:owner/model --ai-index 1  # validate, register, download
refchecker-webui check --paper ./paper.pdf --ai-detection local \
    --ai-detection-consent --detectors hf:owner/model
refchecker-webui check --remove-detector hf:owner/model
```

In the web UI the same search box and "Add by id" field are under **Settings → AI Detection**.

### AI marks & chatbot traces (opt-in, advisory)

Separate checks, off by default, that look for things AI tools leave behind
instead of judging writing style:

- **Leftover chatbot text**: citation codes such as `oaicite`, links with
  `utm_source=chatgpt.com`, sentences such as "As an AI language model, I …" and
  unfilled blanks, each quoted with its page. Also runs with AI-text detection.
- **Content Credentials (C2PA)**: validates the signature in the PDF and its
  JPEG pictures and names the signer. Needs the `provenance` extra.
- **OpenAI marks in pictures**: sends the PDF's pictures, never its text, to
  OpenAI with your own key.
- **SynthID-Text with your own keys**: for models run with keys you hold.
- **PDF metadata**: the producing program, and whether it names an AI tool.

A finding means a tool was probably used at that spot; finding nothing is not
evidence of human authorship. The text watermarks of Claude, ChatGPT and Gemini
cannot be read here: only the companies can do that. The app says so, with links
to request access.

```bash
academic-refchecker --list-watermark-providers
academic-refchecker --paper ./paper.pdf --chatbot-traces --provenance-metadata
academic-refchecker --paper ./paper.pdf --openai-provenance
academic-refchecker --paper-list papers.txt --watermark-profile NAME
```

`refchecker-webui check` takes the same options.

Web: Settings → AI Detection → AI marks & chatbot traces. The result is stored
with the check and included in exports. The limits of each check, the profile
format and how to read a result are in the README section
[AI Marks & Chatbot Traces](../README.md#ai-marks--chatbot-traces).

### Per-reference chat (full-text grounded) & Summarize

The Article Assistant offers **Chat-with-PDF** and **Summarize**, grounded in the
article's full text where available, with an honest **TL;DR/abstract fallback**
when full text is missing and an honest abstain when no text exists at all.
**Chat and Summarize can use separate model selections** (configure each in
Settings); an empty-state prompts you to configure a model if none is set. A
per-reference "Chat about this reference" button grounds the conversation on that
single reference. Web/desktop only.

### Share & export

One click produces a **self-contained HTML report** (references + verdicts +
AI-detection visuals inline), with options to **publish a link** (GitHub Gist),
export **Markdown / PDF / DOCX**, export an animated **video** walkthrough (WebM),
and export **RIS** (with the verifier's *corrected* metadata) for Zotero /
EndNote / Mendeley / Rayyan / Papers / RefWorks. The interactive share surface is
web/desktop only; from the CLI use `academic-refchecker --report-file` /
`--report-format {json,jsonl,csv,text,ris}` for machine-readable reports.

**Send to Zotero.** The Export menu's *Send to Zotero (one-click)* adds the
bibliography straight to a Zotero desktop app running on the same computer
(into the collection currently selected in Zotero). It always sends the
verifier-*corrected* metadata — the same entries the *Corrected bibliography*
RIS export writes — never a value that was flagged as wrong. If Zotero is not
running, or RefChecker is hosted on another machine (multi-user deployments
never attempt it), the same entries are downloaded as a `.ris` file to import
instead. No Zotero account or API key is involved: the backend only relays to
Zotero's local connector on `127.0.0.1:23119`.

Path parity: the one-click push is a **web/desktop-only affordance** — it is
transport to an app on the user's machine, not checking logic. The CLI and the
bulk runner reach Zotero through the shared core instead:
`--report-file refs.ris --report-format ris` writes an RIS file of the
verifier-corrected entries (Zotero: *File → Import*). As with every CLI report
it covers the references that had a finding; references that could not be
verified or were flagged as likely hallucinated are left out, because there is
no trustworthy metadata to import for them.

### Live token / $ telemetry

A per-check token + estimated-USD meter tracks every LLM flow (extraction,
hallucination, chat/summarize, AI-detection LLM-judge), with per-provider and
per-kind breakdowns and a cascade-savings hint; it persists across restarts. The
meter UI is web/desktop; the API returns per-request usage so callers can meter
themselves.

### Structured output (`--json`)

`refchecker-webui check --json` prints **one** JSON document to **stdout** while
all progress goes to **stderr** (so stdout stays machine-readable). The document
always carries `paper_title`, `paper_source`, `source_type`, `extraction_method`,
`summary`, and `references`, plus — only when the corresponding flag is set —
`citation_order`, `retractions`, `suggestions`, and `ai_detection`.

### Accounts · Teams · presence

Opt-in multi-user mode adds OAuth sign-in (Google / GitHub / Microsoft),
team-scoped shared checks, collaboration on the same batch, and realtime
shared-batch **presence**. Single-user/local is the default. Full setup —
including the in-app **enable-accounts-&-Teams form with hot-reload** — is in
[MULTIUSER.md](MULTIUSER.md).

## Update notifications

One shared check (`src/refchecker/utils/update_check.py`) powers every surface:

| Surface | What you see |
|---|---|
| Web UI | Top banner with version, release date, collapsible **What's new** (safe markdown), **View release**, **Dismiss** (per version), and the `pip` / `docker pull` upgrade command for the detected deployment. Admin toggle: Settings → Update Notifications (`update_check`). |
| Desktop | Same banner from the Tauri updater manifest (`latest.json` notes) with **Update and restart** + progress. No silent install at startup. |
| CLI | Dim stderr line on an interactive terminal; `--check-update` prints full notes (`academic-refchecker` and `refchecker-webui check`). |
| API | `GET /api/update` (any signed-in user). |

Source: GitHub Releases (`vX.Y.Z` for Python, `desktop-vX.Y.Z` for desktop), PyPI fallback,
cached 12 h (errors 1 h), timeout ≤ 3 s. Opt out: `REFCHECKER_NO_UPDATE_CHECK=1`; off when `CI`
is set; fork override: `REFCHECKER_UPDATE_REPO=owner/name`. Release notes are generated by
`scripts/build_release_notes.py` (docs/RELEASE-NOTES.md entry + commits since the previous tag).

## Crash reports

One shared reporter (`src/refchecker/utils/crash_report.py`) records crashes locally on every
surface; the desktop shell (`tauri-app/src-tauri/src/crash_report.rs`) writes the same JSON
format to the same directory. **Nothing is sent over the network.**

| Surface | What is recorded / where you see it |
|---|---|
| CLI | Unhandled exceptions in `academic-refchecker` and `refchecker-webui check` (source `cli`): one stderr line `RefChecker crashed; a report was saved to <path>`, exit code 1 as before. `--crash-reports` lists saved reports. |
| Bulk / research runs | An unexpected exception inside one paper (source `bulk`). Results and exit codes are unchanged. |
| Backend / API | Any exception escaping a route (source `backend`, context = method + route template, never query values); the client still gets the usual 500. `POST /api/crash-reports` (any signed-in user, 64 KB cap, rate-limited) takes frontend crashes; `GET /api/crash-reports[/{id}]`, `DELETE /api/crash-reports[/{id}]` are admin-only in multi-user mode. |
| Web UI | React render crashes from the app-wide error boundary (with the component stack), `window.onerror` and unhandled promise rejections (source `web-ui`). The error screen says a report was saved and offers **Copy report**. **Settings → Crash reports** lists reports with View / Copy / Download JSON / Delete / Delete all / **Report on GitHub** (copies the report, opens a prefilled issue on the update-check repository; you review and paste). |
| Desktop | The same as the web UI (source `desktop`), plus Rust panics (`desktop`) and a backend sidecar that exits unexpectedly (`sidecar`, with its exit code and last ~100 stderr lines). |

Each report holds: id, UTC timestamp, source, RefChecker / Python version, OS, exception type,
message, traceback, optional context, the last ~200 log lines, and a `count` of repeats.
Before writing, API keys and tokens (`sk-…`, `sk-ant-…`, `ghp_…`, `hf_…`, `AIza…`, JWTs,
`Bearer`/`Authorization` values, `api_key=`/`token=`/`password=`/`secret=` values), email
addresses and the home directory (→ `~`) are redacted; request bodies and paper contents are
never recorded. Location: `$REFCHECKER_CRASH_DIR`, else `<cache dir>/crash-reports`
(`$REFCHECKER_CACHE_DIR` or `~/.cache/refchecker`). The newest 50 are kept; the same crash
within an hour increments `count`. Opt out: `REFCHECKER_NO_CRASH_REPORTS=1`.

---

## See also

- [README — feature matrix & CLI](../README.md#feature-matrix-web--desktop--cli--api)
- [Multi-user & Teams setup](MULTIUSER.md)
- [Web UI guide](web-ui.md)
- [Testing guide](testing.md)
