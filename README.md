# RefChecker

<p align="center">
  <img alt="RefChecker" src="assets/hero.svg" width="100%">
</p>

<p align="center">
  <strong>Validate reference accuracy in academic papers.</strong><br>
  Catch citation errors, fabricated references, and metadata mismatches before they reach reviewers.
</p>

<p align="center">
  <img alt="Extract, verify, compare, report" src="assets/flow.svg" width="100%">
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> •
  <a href="#features">Features</a> •
  <a href="#web-ui">Web UI</a> •
  <a href="#cli">CLI</a> •
  <a href="#hallucination-detection">Hallucination Detection</a> •
  <a href="docs/PAPER.md">The Paper</a> •
  <a href="#deployment">Deployment</a>
</p>

<p align="center">
  <a href="https://github.com/markrussinovich/refchecker/releases/download/desktop-latest/RefChecker-macos-arm64.dmg">
    <img alt="Download for macOS" src="assets/download-macos.svg" height="56">
  </a>
  &nbsp;
  <a href="https://github.com/markrussinovich/refchecker/releases/download/desktop-latest/RefChecker-windows-x64.msi">
    <img alt="Download for Windows" src="assets/download-windows.svg" height="56">
  </a>
</p>

<p align="center">
  <sub>
    Linux: <a href="https://github.com/markrussinovich/refchecker/releases/download/desktop-latest/RefChecker-linux-x64.AppImage">.AppImage</a> ·
    <a href="https://github.com/markrussinovich/refchecker/releases/download/desktop-latest/RefChecker-linux-x64.deb">.deb</a> ·
    <a href="https://github.com/markrussinovich/refchecker/releases/tag/desktop-latest">all builds</a>
  </sub>
</p>

<p align="center">
  <sub>Native desktop builds powered by <a href="tauri-app/">Tauri</a> · Built by GitHub Actions on <code>desktop-v*</code> tags; signing depends on configured release keys.</sub>
</p>

---

## Overview

RefChecker verifies citations against **Semantic Scholar**, **OpenAlex**, **CrossRef**, **DBLP**, **ACL Anthology** and **PubMed**, and uses LLM-powered deep web search to flag likely fabricated references. When the LLM finds a more likely source than the first database match, RefChecker re-verifies the citation against the LLM-found metadata before deciding whether it is an error or a hallucination. It supports single papers, bulk batches, and automated scanning of entire OpenReview venues.

It can also check whether a cited work [supports the sentence that cites it](docs/CITATION_CHECK.md), [find open-access full text](docs/FULLTEXT_FINDER.md), and [build a table from a set of papers](docs/DATASET_CURATOR.md) with the source of every value.

Use it three ways from one shared engine: a **[Web UI](#web-ui)** (also packaged as a native desktop app), a **[CLI](#cli)** for single papers and scripted runs, and an **[HTTP API](docs/web-ui.md)**. Start at **[Quick Start](#quick-start)**.

*Built by Mark Russinovich with AI assistants (Cursor, GitHub Copilot, Claude Code). [Watch the deep dive video](https://www.youtube.com/watch?v=n929Alz-fjo).*

> 📄 **Bulk scanning, by example.** RefChecker is the pipeline behind
> *[Phantom References: Hallucinated Citations That Survive Peer Review at Top-Tier Conferences](https://arxiv.org/abs/2607.00738)*,
> which used the same [bulk scan](#bulk-checking) to audit every accepted paper at ICLR, ICML,
> NeurIPS, and USENIX Security — finding that in 2025 roughly **one in twenty** NeurIPS and
> USENIX Security papers carried at least two likely hallucinated references, at about **$0.04
> per paper**. **[Read the summary →](docs/PAPER.md)**

---

## 🆕 Recent updates

Release highlights have moved to **[docs/RELEASE-NOTES.md](docs/RELEASE-NOTES.md)**.
For every build, see the
[full release list](https://github.com/markrussinovich/refchecker/releases).

---

## Contents

- [The Paper: *Phantom References*](docs/PAPER.md)
- [Release Notes](docs/RELEASE-NOTES.md)
- [Quick Start](#quick-start)
- [Features](#features)
- [Feature Matrix (Web / Desktop / CLI / API)](#feature-matrix-web--desktop--cli--api)
- [Sample Output](#sample-output)
- [Install](#install)
- [Web UI](#web-ui)
- [CLI](#cli)
- [Hallucination Detection](#hallucination-detection)
- [AI-Generated Text Detection](#ai-generated-text-detection)
- [AI Marks & Chatbot Traces](#ai-marks--chatbot-traces)
- [Bulk Checking](#bulk-checking)
- [OpenReview Integration](#openreview-integration)
- [Output & Reports](#output--reports)
- [Deployment](#deployment)
  - [Docker](#docker)
  - [Multi-User Server (OAuth)](#multi-user-server-oauth)
  - [Deploy to Render](#deploy-to-render)
- [Configuration](#configuration)
- [Local Database](#local-database)
- [Testing](#testing)
- [License](#license)

---

## Quick Start

### Web UI (Docker)

```bash
docker run -p 8000:8000 ghcr.io/markrussinovich/refchecker:latest
```

Open **http://localhost:8000** in your browser.

### Web UI (pip)

```bash
pip install academic-refchecker[llm,webui]
refchecker-webui
```

### CLI (pip)

```bash
pip install academic-refchecker[llm]
academic-refchecker --paper 1706.03762
academic-refchecker --paper /path/to/paper.pdf
```

LLM extraction is generally more accurate, but PDFs can fall back to GROBID when no extraction LLM is configured. Deep hallucination checks require a hallucination-capable LLM provider: OpenAI, ChatGPT, Anthropic, Google, or Azure.

> **Tip:** Set `SEMANTIC_SCHOLAR_API_KEY` for 1-2s per reference vs 5-10s without.

---

## Features

| Category | What it does |
|----------|-------------|
| **Input formats** | ArXiv IDs/URLs, PDFs, LaTeX (.tex), BibTeX (.bib/.bbl), plain text |
| **Verification sources** | Semantic Scholar, OpenAlex, CrossRef, DBLP, ACL Anthology, PubMed (NCBI E-utilities), DataCite, official USENIX Security proceedings |
| **LLM extraction** | OpenAI, ChatGPT plan usage, Anthropic, Google, Azure, or local vLLM for parsing complex bibliographies |
| **Metadata checks** | Titles, authors, years, venues, DOIs, ArXiv IDs, URLs |
| **Smart matching** | Handles formatting variations (BERT vs B-ERT, pre-trained vs pretrained) |
| **Hallucination detection** | Flags likely fabricated references using deterministic pre-filters, LLM deep web search, and metadata reverification when the LLM finds a better match |
| **AI-generated-text detection** (opt-in) | Optionally analyzes the body text of each checked article for AI-generated-likelihood, returning a low/medium/high band plus advisory flagged passages. Three engines: a local model (offline, downloadable, including any Hugging Face classifier you add by id), an LLM judge (reuses your configured LLM), or an external API (Pangram/GPTZero/Sapling/AssetFeed). **Advisory only** — detection is unreliable on technical and non-native-English academic writing, so results are framed as a self-check and never as proof of misconduct. Enable under Settings → AI Detection. |
| **Bulk checking** | Upload multiple files or a ZIP in the Web UI; use `--paper-list` or `--openreview` in the CLI |
| **OpenReview scanning** | Fetch all accepted (or submitted) papers for a venue and scan them in one command |
| **Reports** | JSON, JSONL, CSV, or text — with error details, corrections, and hallucination assessments |
| **Citation check** | Opens the paper beside its references and claims. References are grouped by how well they match a record; each claim is compared with the cited work's open-access text, abstract or a PDF you supply. Every quote shown was found word for word in the source by code. Needs a language model; its accuracy has not been measured. See [docs/CITATION_CHECK.md](docs/CITATION_CHECK.md) |
| **Full-text finder** | Finds a legal open-access copy and its supplementary files by DOI, PMID, PMCID, arXiv ID or title, and records what each source answered. Paywalls are not bypassed. See [docs/FULLTEXT_FINDER.md](docs/FULLTEXT_FINDER.md) |
| **Dataset curator** | Extracts the fields you define from papers into a table. Each value keeps the quoted text, page or cell it came from. Needs a language model, and values need human review. See [docs/DATASET_CURATOR.md](docs/DATASET_CURATOR.md) |
| **Kinds of "not found"** | Separates works that are not public (personal communications, data on file) and works the databases rarely hold (reports, some non-English articles) from references that no source has. See [docs/REFERENCE-KINDS.md](docs/REFERENCE-KINDS.md) |
| **Cited page and DOI** | For a reference no source has, says which article stands at the cited page or DOI, and names another article by the same first author in that volume. A hint, never a verdict. See [docs/FEATURES.md](docs/FEATURES.md#cited-page-and-doi) |
| **Corrections** | Auto-generates corrected BibTeX, plain-text, and bibitem entries for each error |
| **Visual analysis** | **3D reference-library graph** (Obsidian-style), real per-paper **citation graph**, and a **native-feeling document viewer** with zoom + in-document find |
| **Share & export** | **Self-contained HTML report**, **publish-to-web link** (GitHub Gist), an **animated video** walkthrough, and **RIS** export for Zotero / EndNote / Mendeley |
| **Web UI** | Real-time progress, history sidebar, batch tracking, split extraction/hallucination LLM settings, export (Markdown/text/BibTeX), dark mode |
| **Multi-user hosting** | OAuth sign-in (Google, GitHub, Microsoft), per-user rate limiting, admin controls |

USENIX Security citations missing from the bibliographic indexes are checked
against the official conference program and paper-page citation metadata.
Discovery uses the venue and year, or an explicit USENIX Security presentation
URL. This fallback is automatic in CLI, bulk, and WebUI checks, caches pages,
and respects USENIX's 10-second crawl delay.

---

## Feature Matrix (Web / Desktop / CLI / API)

RefChecker ships in four access methods that share **one** verification engine
(`ProgressRefChecker`). The table below shows where each capability is available.
The **CLI** column lists the exact flag — these match `refchecker-webui check --help`
([CLI guide](#cli) below). UI-interactive surfaces (in-app viewers, graphs, share
video, author hovers) are **web/desktop-only** and are documented as such. For
per-feature guides see [docs/FEATURES.md](docs/FEATURES.md); for multi-user setup
see [docs/MULTIUSER.md](docs/MULTIUSER.md).

Legend: ✅ available · — not applicable to that surface · 🌐 needs a hosted/multi-user server.

| Capability | Web UI | Desktop (Tauri) | CLI | API | Notes |
|---|:---:|:---:|:---:|:---:|---|
| Reference verification (S2 / OpenAlex / CrossRef / DBLP / ACL / PubMed) | ✅ | ✅ | ✅ | ✅ | Core engine; identical results across surfaces |
| LLM extraction (Anthropic / OpenAI / ChatGPT / Google / Azure / vLLM) | ✅ | ✅ | ✅ `--llm-provider` | ✅ | `--no-llm` for regex/structural only |
| Live model list (query the provider for its current models) | ✅ | ✅ | ✅ `--list-models [PROVIDER]` | ✅ `POST /api/llm-configs/models` | Any model id can still be typed; a built-in list is shown, and labelled, only when the provider cannot be queried |
| Hallucination detection (deep web search) | ✅ | ✅ | ✅ `--check-hallucinations` | ✅ | Needs a web-search-capable provider; see [Hallucination Detection](#hallucination-detection) |
| Inline-citation numbering/ordering check | ✅ | ✅ | ✅ `--check-citation-order` | ✅ | Scheme-aware; **abstains** when unclear |
| Notices: retractions, concerns, corrections, journal version of preprints | ✅ | ✅ | ✅ `--check-retractions` (single and bulk) | ✅ | Crossref with Retraction Watch, OpenAlex, arXiv |
| Gap-finder / co-citation suggestions | ✅ | ✅ | ✅ `--suggest-missing` | ✅ | OpenAlex-resolved real works only |
| Enrichment (counts · abstract · claim/TL;DR · funding · author metrics incl. ORCID · h-index) | ✅ | ✅ | ✅ on by default (`--no-enrich`) | ✅ | Mirrors the web/API default |
| Add-to-reference-list (dedup + renumbered list + tracked PDF diff) | ✅ | ✅ | — | — | Interactive editing surface |
| AI-generated-text detection (opt-in, advisory) | ✅ | ✅ | ✅ `--ai-detection {local,llm-judge,api}` + `--ai-detection-consent` | ✅ | Opt-in + consent required; never proof of misconduct |
| AI marks & chatbot traces (opt-in, advisory) | ✅ | ✅ | ✅ `--chatbot-traces` · `--provenance-metadata` · `--openai-provenance` · `--watermark-profile` · `--list-watermark-providers` | ✅ | Leftover chatbot text, Content Credentials, OpenAI picture marks, own-key SynthID-Text; cannot read the text watermarks of Claude, ChatGPT or Gemini; "none found" ≠ human |
| Multi-detector compare + checkbox export (RAID-informed roster) | ✅ | ✅ | ✅ `--detectors key1,key2` · `--list-detectors` | ✅ | Per-detector scores shown honestly; no synthetic ensemble; uninstalled ⇒ abstains |
| Add a Hugging Face detector by id · search the Hub | ✅ | ✅ | ✅ `--add-detector hf:<repo>` · `--search-detectors` | ✅ | Never runs repo code; uncalibrated until calibrated |
| Detector calibration on known-human text | shows status | shows status | ✅ `--calibrate-detector KEY --human-text PATH` | ✅ | The corpus is a local folder, so calibration runs from the CLI |
| Local databases for offline / faster verification | ✅ | ✅ | ✅ `--database-dir` / `--s2-db` / … | ✅ | Same resolver across surfaces |
| Structured machine-readable output | ✅ | ✅ | ✅ `--json` | ✅ (JSON responses) | Progress to **stderr**, JSON to **stdout** |
| Bulk / batch checking | ✅ | ✅ | ✅ (`academic-refchecker --paper-list` / `--openreview`) | ✅ | See [Bulk Checking](#bulk-checking) |
| Citation check (reference groups · claims compared with the cited work · JSON/CSV) | ✅ **Open citation check** in the results | ✅ | ✅ `--check-claims` · `--evaluate-claims` | ✅ | Claims need a language model and a limit you set; see [docs/CITATION_CHECK.md](docs/CITATION_CHECK.md) |
| Open-access full-text finder | ✅ Sidebar → **Full text & datasets** | ✅ | ✅ `--find-full-text` | ✅ | See [docs/FULLTEXT_FINDER.md](docs/FULLTEXT_FINDER.md) |
| Dataset curator (values with their source · XLSX/CSV) | ✅ Sidebar → **Full text & datasets** | ✅ | ✅ `--curate` · `--propose-schema` | ✅ | See [docs/DATASET_CURATOR.md](docs/DATASET_CURATOR.md) |
| Optional sources (Europe PMC · Open Library) | ✅ Settings → General | ✅ | ✅ `--extra-sources` | ✅ | Off by default; see [docs/REFERENCE-KINDS.md](docs/REFERENCE-KINDS.md) |
| Research export (per-reference CSV/JSONL · papers · summary · manifest; no-LLM mode, sampling, resume) | ✅ Bulk → **Research export** | ✅ | ✅ `--paper-list … --research-export PREFIX` | ✅ `POST /api/research/runs` | Same `refchecker.core.research_cli` run sequence on every surface; flags are candidates for review, not findings. See [docs/RESEARCH.md](docs/RESEARCH.md) |
| Per-source answers and not-found rule (`source_answers` · `--not-found-min-sources K` · `--not-found-sources LIST`) | ✅ Bulk → **Research export** | ✅ | ✅ | ✅ `not_found_sources` form field | Failed, skipped and not-applicable sources never count as "not found"; see [docs/RESEARCH.md](docs/RESEARCH.md#not-found-or-could-not-check) |
| Validation sheets + rater scoring (Wilson 95% CI · false-omission · Cohen's/Fleiss' kappa) | ✅ Research & Benchmark panel | ✅ | ✅ `--validation-sample N` · `--validation-score KEY SHEET…` | ✅ `/api/research/runs/{id}/validation-*` | Same `refchecker.core.validation` code |
| Benchmark against a labelled set (confusion matrix · precision/recall/FPR per rule · per group) | ✅ Research & Benchmark panel | ✅ | ✅ `--benchmark FILE` | ✅ `POST /api/benchmark/runs` | Same `refchecker.core.benchmark` code; column / label overrides in the UI |
| Native PDF viewers (find · in-PDF citation links · color coding · pinch-zoom) | ✅ | ✅ | — | — | Interactive UI surface (R02/R28/R42) |
| Seen-library graphs (radial + Obsidian-style 3D) + per-paper citation graph | ✅ | ✅ | — | — | Interactive UI surface |
| Similar papers + "Cites & Refs" + common-works view | ✅ | ✅ | — | — | Interactive UI surface |
| Per-reference chat (full-text grounded, TL;DR fallback) + Summarize | ✅ | ✅ | — | — | Separate model selection per feature |
| Share / export (HTML · Markdown · PDF · DOCX · RIS · video) | ✅ | ✅ | ✅ `refchecker-webui check --export FILE` · `--report-format ris` | — | The video is web and desktop only |
| Author / journal hover cards (h-index · ORCID · guidelines) | ✅ | ✅ | — | — | Interactive UI surface |
| Live token / $ telemetry per LLM flow (R47) | ✅ | ✅ | — | ✅ (per-request usage) | UI meter is web/desktop; usage is returned by the API |
| Accounts · Teams · realtime shared-batch presence (R26/R27) | 🌐 | 🌐 | — | 🌐 | Opt-in multi-user mode; see [Multi-User Server](#multi-user-server-oauth) |
| Support menu (email + open a GitHub issue) | ✅ | ✅ | — | — | In-app header menu |
| Update notice with release notes | ✅ banner | ✅ banner + **Update and restart** | ✅ stderr line · `--check-update` | ✅ `GET /api/update` | Shared check (GitHub Releases, PyPI fallback), cached 12 h; off in CI / with `REFCHECKER_NO_UPDATE_CHECK=1`; see [Update notifications](#update-notifications) |
| Local crash reports (redacted, never sent) | ✅ Settings → Crash reports | ✅ same + Rust panics / sidecar exits | ✅ stderr line · `--crash-reports` | ✅ `/api/crash-reports` | Shared `refchecker.utils.crash_report`; opt out with `REFCHECKER_NO_CRASH_REPORTS=1`; see [Crash reports](#crash-reports) |

> **Single-user vs multi-user.** Web/Desktop/CLI all run **single-user/local by
> default** — no login, no team, no presence. Accounts, Teams, and shared-batch
> presence light up only when you enable multi-user mode (set `REFCHECKER_MULTIUSER=true`
> **and** configure an OAuth provider, or use the in-app **Accounts & Teams** form
> with hot-reload). The CLI is always single-user and never makes a team/collaboration
> claim. Full setup: [docs/MULTIUSER.md](docs/MULTIUSER.md).

---

## Sample Output

### Web UI

A completed check of [*Attention Is All You Need*](https://arxiv.org/abs/1706.03762), without a language model:

![A completed check: paper details, summary of the verdicts, and the first references](assets/webui.png)

Each reference shows the reason for its verdict first, with the cited and the found value side by side:

![A reference with a venue warning, a suggestion and the matched record](assets/webui-references.png)

**Open citation check** puts the paper beside its references and claims:

![The citation check: the paper on the left, references grouped by how well they match a record on the right](assets/webui-citation-check.png)

### CLI — Startup banner

Running the CLI prints an environment + capabilities banner (colourised on a TTY,
plain when piped). `--help` lists the full options and examples.

<p align="center">
  <img alt="RefChecker CLI startup banner" src="assets/cli-banner.svg" width="760">
</p>

<p align="center">
  <sub>The banner prints to <strong>stderr</strong> (so machine-readable stdout like <code>--report-format json</code> stays clean). <code>NO_COLOR=1</code> disables colour · <code>FORCE_COLOR=1</code> forces it.</sub>
</p>

<details>
<summary><strong>CLI output — single-paper scan</strong> (errors, warnings, summary)</summary>

```
📄 Processing: Attention Is All You Need
   URL: https://arxiv.org/abs/1706.03762

[1/45] Neural machine translation in linear time
       Nal Kalchbrenner et al. | 2017
       ⚠️  Warning: Year mismatch: cited '2017', actual '2016'

[2/45] Effective approaches to attention-based neural machine translation
       Minh-Thang Luong et al. | 2015
       ❌ Error: First author mismatch: cited 'Minh-Thang Luong', actual 'Thang Luong'

[3/45] Deep Residual Learning for Image Recognition
       Kaiming He et al. | 2016 | https://doi.org/10.1109/CVPR.2016.91
       ❌ Error: DOI mismatch: cited '10.1109/CVPR.2016.91', actual '10.1109/CVPR.2016.90'

============================================================
📋 SUMMARY
📚 Total references processed: 68
❌ Total errors: 55  ⚠️ Total warnings: 16  ❓ Unverified: 15
```

</details>

<details>
<summary><strong>CLI output — hallucination flagging</strong></summary>

```
[5/7] Efficient Neural Network Pruning Using Iterative Sparse Retraining
      Shuang Li, Yifan Chen | 2019
      ❓ Could not verify
      🚩 Hallucination assessment: LIKELY
         A web search for the exact title and authors yields no results in any
         academic database. The paper does not appear in ICML 2019 proceedings,
         indicating it is probably fabricated.
```

</details>

> Full CLI usage, flags, and examples are in the [CLI](#cli) section below.

---

## Install

### PyPI (recommended)

```bash
pip install academic-refchecker[llm,webui]  # Web UI + CLI + LLM providers
pip install academic-refchecker[llm]        # CLI + LLM providers; recommended for best extraction and hallucination checks
pip install academic-refchecker             # CLI only; PDFs can still fall back to GROBID when available
```

> **Do not install tags `v3.3.0` to `v3.4.4` of the ArioMoniri/refchecker fork with `pip install git+…`.**
> Those tags point at older code and install version 3.1.0. The files attached to these releases are
> correct, so install the wheel instead, for example:
>
> ```bash
> pip install https://github.com/ArioMoniri/refchecker/releases/download/v3.4.2/academic_refchecker-3.4.2-py3-none-any.whl
> ```
>
> Tags from `v3.4.5` on are correct.

### From Source (development)

```bash
git clone https://github.com/markrussinovich/refchecker.git && cd refchecker
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[llm,webui]"
pip install -r requirements-dev.txt                  # pytest, playwright, etc.
```

**Requirements:** Python 3.11+. Node.js 22.12+ (22.x, 24.x, or 26+) is only needed for Web UI frontend development.

---

## Web UI

The Web UI provides real-time progress, check history, batch tracking, and one-click export of corrections.

The Summary **Export** menu offers the original bibliography, the full corrected
bibliography, **corrections only** (entries with verified changes), and a
side-by-side diff. Corrections use verifier-supplied fields even when no complete
corrected citation was stored; unresolved findings remain visible in diff reports.
Corrections-only files contain corrected citations, not verification reports or
error details, and omit unchanged entries and ordinary metadata enrichment.
Explicit issue fixes are included for older checks even when displayed metadata
already contains the corrected value and no original-citation snapshot was saved.
Unchanged fields retain the original citation values when available. Exports
preserve existing BibTeX keys, keep corrected identifiers and their links
consistent, and sort by the values in the selected bibliography mode.
Author names prefer OpenAlex profile links when available. Google Scholar remains
a secondary card link: a known profile when metadata provides one, otherwise a
name search. Card statistics come from OpenAlex/Semantic Scholar, not Google Scholar.
For PDFs, checked-paper authors are extracted from a recognizable title-page
byline before consulting scholarly indexes, so unindexed papers can show author
cards too. Affiliations, anonymous bylines, and ambiguous layouts are not treated
as author names; unavailable scholarly profiles do not fabricate statistics.

LLM extraction is preferred, but PDF uploads and direct PDF URLs can fall back to GROBID. Hallucination checks use a separate hallucination LLM selection when one is configured; otherwise the UI falls back to the selected extraction LLM only if that provider supports web search. Local vLLM can be used for extraction, but hallucination checks require OpenAI, ChatGPT, Anthropic, Google, or Azure.

```bash
refchecker-webui                    # default: http://localhost:8000
refchecker-webui --port 9000        # custom port
```

**Key features:**

- **Single check** — paste an ArXiv URL/ID or upload a PDF/BibTeX/LaTeX file
- **Bulk check** — upload multiple files (up to 1000) or a single ZIP archive; papers are grouped into a batch with a progress bar
- **Bulk URL list** — paste up to 1000 URLs or ArXiv IDs (one per line) to check in a single batch
- **Status dashboard** — filterable badge counts for errors, warnings, unverified, and hallucinated references
- **Reference cards** — per-reference details with corrections, source links (Semantic Scholar, ArXiv, DOI), and hallucination assessment
- **Export** — download corrections as Markdown, plain text, or BibTeX
- **History sidebar** — browse and re-run previous checks; batches are grouped together
- **Settings** — separate extraction and hallucination LLM provider/model selection, API key management, Semantic Scholar key validation, local database directory, dark/light/system theme

#### Frontend Development

```bash
cd web-ui && npm install && npm start     # http://localhost:5173
```

Or run backend and frontend separately:

```bash
# Terminal 1 — Backend
python -m uvicorn backend.main:app --reload --port 8000

# Terminal 2 — Frontend
cd web-ui && npm run dev
```

The built interface is not committed. To serve it from the backend in a source
checkout (as the wheel and the desktop app do), build it into `backend/static/`:

```bash
cd web-ui && npm ci && npm run build && rm -rf ../backend/static && cp -R dist ../backend/static
```

`./build.sh` does this before packaging the wheel.

See [web-ui/README.md](web-ui/README.md) for more.

---

## CLI

```bash
# ArXiv (ID or URL)
academic-refchecker --paper 1706.03762
academic-refchecker --paper https://arxiv.org/abs/1706.03762

# DOI, PMID or PMCID (reads the deposited reference list)
academic-refchecker --paper 10.1038/nature14539

# Local files (PDF, LaTeX, text, BibTeX), or a document on standard input
academic-refchecker --paper paper.pdf
academic-refchecker --paper paper.tex
academic-refchecker --paper refs.bib
cat refs.bib | academic-refchecker --paper -

# With LLM extraction (recommended for complex bibliographies)
academic-refchecker --paper paper.pdf --llm-provider anthropic

# Save human-readable output
academic-refchecker --paper 1706.03762 --output-file errors.txt

# Save structured report (JSON, JSONL, CSV, or text)
academic-refchecker --paper 1706.03762 --report-file report.json --report-format json

# One JSON document on stdout, for scripts
academic-refchecker --paper refs.bib --no-llm --json | jq .summary

# Bulk: check a list of papers
academic-refchecker --paper-list papers.txt --report-file report.json

# OpenReview: fetch and scan an entire venue
academic-refchecker --openreview iclr2024 --report-file report.json

# OpenReview: fetch the paper list only and save it to a custom path
academic-refchecker --openreview aistats2025 --openreview-list-only --openreview-output-file paper_lists/aistats2025.txt
```

### In scripts and CI

Results go to stdout; progress, warnings and errors go to stderr. With `--json` (or `--report-file -`) stdout holds only the
report, and `--json` prints one valid document even when the run fails: `{"error": "...", "exit_code": 1}`.

| Exit code | Meaning |
|---|---|
| 0 | Finished. Findings do not change the exit code; read the report for them |
| 1 | Wrong options, a missing file, key or package, or an output file that could not be written |
| 2 | `--research-export` only: some papers failed |
| 3 | No references could be read from the paper, or from any paper of a list |
| 4 | Stopped by SIGTERM or `--max-runtime`. What was checked is saved; the same command resumes a list or research export |
| 130 | Stopped with Ctrl-C or a second signal. The report covers what was checked; run a list or research export again to continue it |

To fail a build on errors:

```bash
academic-refchecker --paper refs.bib --no-llm --json > report.json &&
  jq -e '.summary.total_errors_found == 0' report.json
```

`refchecker-webui check` uses the same exit codes, except 2 and 4, which need a list of papers or a time limit.

### All CLI Options

<details>
<summary><strong>Show the flags</strong> (input, LLM, hallucination, sources, output, benchmark)</summary>

```
Input (choose one):
  --paper PAPER              arXiv ID or URL, DOI, PMID, PMCID, PDF or OpenReview URL, or a local .pdf, .tex, .bbl,
                             .bib or .txt file, a .csv/.tsv reference list, a folder or a glob; '-' reads the document
                             from standard input
  --paper-list PATH          List of papers: arXiv ids, DOIs, PMIDs, PMCIDs, OpenAlex ids, URLs, files,
                             directories or globs, one per line, or a CSV with an id column ('-' for standard input).
                             A CSV with a citation column holds your own reference lists
  --openreview VENUE         Fetch papers from a supported OpenReview venue (iclr, icml, aistats, uai, corl)
  --openreview-status MODE   accepted (default) or submitted
  --openreview-list-only     Fetch the OpenReview paper list and exit without scanning
  --openreview-output-file PATH
                            Custom path for the generated OpenReview paper list

LLM:
  --no-llm                   Never call a model
  --llm-provider PROVIDER    openai, chatgpt, anthropic, google, azure, vllm, or litellm
  --llm-model MODEL          Override the default model for the provider (any model id)
  --list-models [PROVIDER]   List the models the provider currently serves and exit
                            (default: --llm-provider, else every provider with a key; "all" for every provider)
  --llm-endpoint URL         Custom endpoint (e.g. local vLLM server)
  --llm-api-key KEY          Key for --llm-provider (an environment variable is safer: other users of the computer
                             can see command lines)
  --llm-parallel-chunks      Enable parallel LLM chunk processing (default)
  --llm-no-parallel-chunks   Disable parallel LLM chunk processing
  --llm-max-chunk-workers N  Max workers for parallel LLM chunks (default: 4)
  --hallucination-provider PROVIDER
                            Separate provider for deep hallucination checks: openai, chatgpt, anthropic, google,
                            azure, or litellm
  --hallucination-model MODEL
                            Override the hallucination-check model (any model id)
  --hallucination-endpoint URL
                            Custom endpoint for the hallucination-check provider
  --hallucination-api-key KEY
                            Key for the hallucination-check provider
  --check-hallucinations     Stop with an error when the hallucination check cannot run (it runs anyway when it can)

Verification:
  --database-dir PATH        Directory containing local DBs: semantic_scholar.db, openalex.db, crossref.db, dblp.db, acl_anthology.db
  --s2-db PATH               Path to local Semantic Scholar database
  --openalex-db PATH         Path to local OpenAlex database
  --crossref-db PATH         Path to local CrossRef database
  --dblp-db PATH             Path to local DBLP database
  --acl-db PATH              Path to local ACL Anthology database
  --update-databases         Install/update configured local databases
  --openalex-since DATE      Only ingest OpenAlex partitions newer than YYYY-MM-DD during updates
  --openalex-min-year YEAR   Only ingest OpenAlex works published in YEAR or later during updates
  --db-path PATH             (Deprecated) alias for --s2-db
  --semantic-scholar-api-key KEY   Override SEMANTIC_SCHOLAR_API_KEY env var
  --s2-rps N                 Semantic Scholar requests per second, shared by all threads (default 1.0 with a key, 0.5 without)
  --s2-max-attempts N        Attempts per Semantic Scholar request on 429/5xx/timeout (default 6)
  --extra-sources LIST       Also ask europe_pmc and/or open_library when the standard sources have no match
  --structured-sources LIST  Where the reference list of a DOI, PMID or PMCID comes from (default: jats,crossref)
  --contact-email EMAIL      Contact address sent to services that ask for one (or REFCHECKER_CONTACT_EMAIL)
  --ncbi-api-key KEY         NCBI key for higher PubMed limits (or NCBI_API_KEY)
  --disable-parallel         Run verification sequentially
  --max-workers N            Max parallel verification threads (default: 6)

Running:
  --max-runtime TIME         Stop after TIME (2h, 90m, 1h30m), save, exit with code 4. SIGTERM does the same.
                             The same command resumes a list, also within a paper
  --progress-only            Print progress, failures and rate limits but no findings. The files are complete

Output:
  --output-file [PATH]       Human-readable output (default: reference_errors.txt)
  --report-file PATH         Structured report (includes hallucination assessments); '-' for stdout
  --report-format FORMAT     json (default), jsonl, csv, text, or ris (Zotero/EndNote import)
  --json                     One JSON document on stdout (same as --report-file - --report-format json)
  --cache DIR                Keep PDFs and extracted bibliographies in DIR for repeated runs
  --debug                    Verbose logging on stderr

Benchmark:
  --benchmark FILE           Score RefChecker against a labelled CSV/JSONL/JSON file of references
  --benchmark-output PREFIX  Write PREFIX.results.jsonl (resumable) and PREFIX.summary.json
  --benchmark-sample N       Deterministic sample stratified by label/group (--benchmark-seed)
  --benchmark-label-column   Column with the true label (default: found automatically)
  --benchmark-group-column   Break results down by a column (e.g. hallucination_type)

Other:
  --version                  Print the version and exit
  --check-update             Print the newest release's notes and exit
  --crash-reports            List the locally saved crash reports and exit
```

Longer jobs have their own options, each described in its guide: research exports, sampling and validation
([RESEARCH.md](docs/RESEARCH.md)), `--find-full-text` ([FULLTEXT_FINDER.md](docs/FULLTEXT_FINDER.md)), `--curate` and
`--propose-schema` ([DATASET_CURATOR.md](docs/DATASET_CURATOR.md)), `--check-claims` and `--evaluate-claims`
([CITATION_CHECK.md](docs/CITATION_CHECK.md)). The options for AI text and AI marks are under
[AI-Generated Text Detection](#ai-generated-text-detection) and [AI Marks & Chatbot Traces](#ai-marks--chatbot-traces). `academic-refchecker --help` lists everything.

</details>

### Update notifications

RefChecker tells you when a newer release is out — with the release notes:

- **Web UI** — a banner at the top of the app: *"RefChecker vX.Y.Z is available (you have vA.B.C) · released <date>"*,
  a collapsible **What's new** section (the release notes, rendered as safe markdown),
  **View release**, and **Dismiss** (remembered per version; a newer release shows again).
  It also shows the upgrade command for how the server was deployed (`pip install -U academic-refchecker`
  or `docker pull ghcr.io/markrussinovich/refchecker:latest`; both when unknown).
  Admins can turn it off in **Settings → Update Notifications**.
- **Desktop app** — the same banner, fed by the signed Tauri updater manifest, with an
  **Update and restart** button (download progress, then relaunch). The app no longer
  installs updates silently at startup.
- **CLI** — one dim line on stderr after the banner when an update exists (only on an
  interactive terminal, never on stdout). `academic-refchecker --check-update` (or
  `refchecker-webui check --check-update`) prints the full notes and exits.
- **API** — `GET /api/update` returns `{current, latest, update_available, published_at, notes_markdown, url, …}`.

The check reads GitHub Releases (falling back to PyPI), times out after a few seconds,
is cached for 12 hours under the cache directory, and never blocks or breaks a run when
offline. Disable it with `REFCHECKER_NO_UPDATE_CHECK=1`; it is off automatically when `CI`
is set. A fork can point it at its own releases with `REFCHECKER_UPDATE_REPO=owner/name`.

### Crash reports

When RefChecker crashes, it saves a small JSON crash report **on your computer**. Nothing
is ever sent anywhere automatically.

- **What is saved** — time, where it happened (`cli`, `bulk`, `backend`, `web-ui`, `desktop`,
  `sidecar`), RefChecker / Python version, OS, the error type, message and traceback, a
  little context (for example the API route template or the React component stack) and
  the last ~200 log lines. Request bodies and paper contents are never recorded.
- **Redaction** — before anything is written, API keys and tokens (`sk-…`, `sk-ant-…`,
  `ghp_…`, `hf_…`, `AIza…`, JWTs, `Bearer`/`Authorization` values, `api_key=` / `token=` /
  `password=` / `secret=` values), email addresses and your home folder (shown as `~`)
  are removed. Still, review a report before you share it.
- **Where** — `$REFCHECKER_CRASH_DIR`, else `crash-reports` under the cache directory
  (`$REFCHECKER_CACHE_DIR` or `~/.cache/refchecker`). The desktop app writes its own
  reports (Rust panics, a backend sidecar that exits unexpectedly) to the same place. The
  newest 50 reports are kept, and the same crash repeated within an hour is counted on
  one report instead of creating new files.
- **Seeing them** — **Settings → Crash reports** in the web UI and desktop app (View, Copy,
  Download JSON, Delete, and **Report on GitHub**, which copies the report and opens a
  prefilled issue for you to review and paste into). On the CLI:
  `academic-refchecker --crash-reports` or `refchecker-webui check --crash-reports`.
  After a CLI crash you get one line: `RefChecker crashed; a report was saved to <path>`.
  In multi-user mode only admins can list, read or delete reports.
- **Opt out** — set `REFCHECKER_NO_CRASH_REPORTS=1`.

### `refchecker-webui check` — single-paper checker (web-parity flags)

The `refchecker-webui` command (installed with the `[webui]` extra) has two
subcommands. With no subcommand it **serves** the Web UI / API (the historical
behaviour); the `check` subcommand runs the **same** pipeline the web app uses
(`ProgressRefChecker`) against a single paper from the terminal, exposing the
web/API feature flags — hallucination check, inline-citation numbering/ordering,
retraction screening, gap-finder suggestions, enrichment backfill, and opt-in
AI-text detection. It reuses the real backend implementations (it never forks the
verification, retraction, gap-finder, inline-citation, or AI-detection logic).

```bash
# Serve the Web UI / API (default — no subcommand needed)
refchecker-webui                     # http://localhost:8000
refchecker-webui serve --port 9000   # explicit subcommand form

# Check a single paper from the terminal (examples match `check --help`)
refchecker-webui check --paper 2406.01234
refchecker-webui check --paper ./paper.pdf --json
refchecker-webui check --paper ./refs.bib --check-retractions --suggest-missing
refchecker-webui check --paper ./refs.bib --export report.html --export report.docx --corrections
refchecker-webui check --paper 2406.01234 --check-hallucinations \
    --llm-provider anthropic --llm-model claude-sonnet-4-6
refchecker-webui check --paper ./paper.pdf --ai-detection api \
    --ai-detection-consent --ai-detection-key $PANGRAM_KEY

# Multi-detector AI-text compare (only INSTALLED detectors run; rest abstain)
refchecker-webui check --list-detectors            # roster: installed vs. available
refchecker-webui check --paper ./paper.pdf \
    --ai-detection local --ai-detection-consent \
    --detectors desklib,e5-small-lora
```

**Structured output (`--json`).** A single JSON document is printed to **stdout**;
all progress logging goes to **stderr**, so stdout stays machine-readable. The
document always carries `paper_title`, `paper_source`, `source_type`, `summary`,
and `references`, plus — only when you set the corresponding flag — `citation_order`
(`--check-citation-order`), `retractions` (`--check-retractions`), `suggestions`
(`--suggest-missing`), `ai_detection` (`--ai-detection`) and `watermark`
(the checks under [AI marks & chatbot traces](#ai-marks--chatbot-traces)).

**Reports (`--export FILE`).** Writes the report of the web app's **Export** menu. The ending chooses the format: `.html`,
`.md`, `.pdf`, `.docx`, `.json` or `.bib`. Repeat it for several files; `--corrections` adds each corrected reference.

**Web/desktop-only — not on the CLI.** The native in-app PDF viewers and in-PDF
citation hyperlinks, the seen-library / similar-papers 3D graphs, the shareable
per-check "video", and the author hover/pin profile cards are interactive UI
surfaces, available only in the Web UI and the desktop (Tauri) build. The CLI
makes no team / collaboration claim — it is always single-user/local.

> **Honesty notes (same as `--help`).** No fabrication — every author / paper /
> DOI / count comes from a real resolved source, and checks **abstain** rather than
> emit a wrong badge. Cross-source enrichment backfill is **on by default** (pass
> `--no-enrich` to opt out). AI-generated-text detection is **opt-in and advisory
> only** (never proof of misconduct) — it requires `--ai-detection` plus an explicit
> `--ai-detection-consent` flag.

Run `refchecker-webui check --help` for the full, authoritative flag list.

---

## Hallucination Detection

RefChecker automatically evaluates suspicious references for potential fabrication using deterministic filters, LLM deep web search, and metadata reverification.

### Stage 1 — Deterministic Pre-filter (no LLM needed)

References are flagged for deeper inspection when they exhibit:

- **Unverified status** — not found in Semantic Scholar, OpenAlex, CrossRef, DBLP, ACL Anthology or PubMed
- **Author overlap below 60%** — fewer than 60% of cited authors match any known paper (applies to references with 3+ authors, and not when a group name stands on either side)
- **Identifier conflicts** — DOI or ArXiv ID resolves to a different paper
- **URL verification failure** — cited URL is broken or points to a different paper

References with only minor issues (year off by one, venue variation) are not flagged.

### Stage 2 — LLM Deep Web Search

Flagged references are sent to the configured hallucination LLM for a mandatory web search. The LLM must look for a dedicated page for the cited work, not just a citation in another paper's reference list. It returns a short verdict plus the best link it found and any found title, authors, and year.

Supported hallucination-check providers are **OpenAI**, **ChatGPT**, **Anthropic**, **Google**, and **Azure**. The CLI can use the extraction provider when it is hallucination-capable, or you can pass `--hallucination-provider` / `--hallucination-model` to use a different model. The Web UI exposes the same split as separate extraction and hallucination selectors in Settings.

### Stage 3 — Reverification Against LLM-Found Metadata

When the LLM says the reference is probably real (`UNLIKELY`) and provides found metadata, RefChecker re-runs its normal title, author, and year comparison against that LLM-found metadata. This catches cases where a database lookup matched the wrong edition, version, or similarly titled work. If the cited title/authors/year match the LLM-found source, stale unverified or wrong-match errors can be cleared and the LLM-found URL is added as an `llm_verified` source. If substantive mismatches remain, the reference stays an error rather than being blindly upgraded.

If the LLM cannot find an exact source, or finds only a similar paper with different authors or identifiers, the reference remains suspicious and can be marked as a likely hallucination.

Each reference receives a verdict:

| Verdict | Meaning |
|---------|---------|
| 🚩 **LIKELY** | Probably fabricated — a web search found no such source although one would be expected, or the found source conflicts substantially with the citation. A model that did not search cannot give this verdict only because a reference was not found |
| ❓ **UNCERTAIN** | Inconclusive — may exist but could not be confirmed (for example an old, local or non-English work, or no search was made) |
| ✅ **UNLIKELY** | Probably real — found on a dedicated page with matching title/authors, then rechecked against the cited metadata |

Hallucination assessments appear inline in CLI output, in Web UI reference cards, and in structured reports (JSON/JSONL/CSV) via the `hallucination_assessment` field.

F. Badalova and P. Mayr's independent evaluation using their [manually annotated reference dataset](https://doi.org/10.5281/zenodo.23236264) helped identify weaknesses in RefChecker's accuracy and source coverage and informed subsequent improvements; see their accompanying paper, [*Detecting Hallucinated and Suspicious Citations: What Current Tools Can and Cannot Do* (2026)](https://doi.org/10.48550/arXiv.2607.22693).

---

## AI-Generated Text Detection

> **Opt-in and advisory only.** AI-text detection is unreliable on academic, technical, and non-native-English writing, and on human text polished with AI. RefChecker frames every result as a low/medium/high *likelihood band* with a permanent disclaimer — **never** a binary verdict or proof of misconduct, and never a basis for an accusation, grade, or decision. Expect false alarms on text that people wrote. Below ~300 words, on equation/code/citation-heavy passages, and on text that is not English, it abstains (`inconclusive`): the detectors were trained on English.

When enabled (Settings → AI Detection), each checked article's **body text** is analyzed for AI-generated likelihood, in **single and batch** modes. Results show how many passages scored **high, in between or low**, a **part-by-part** breakdown (about 500 words each), the **highest and lowest scoring sentences** (places to read, not verdicts), and advisory **flagged passages** you can open highlighted in the document — alongside the engine/model used and a permanent disclaimer.

**Run mode.** Settings → *Run mode* controls what a check actually runs:

| Mode | Reference checking | AI detection |
|------|:---:|:---:|
| **References only** (turn AI detection off) | ✅ | — |
| **Reference check + AI detection** | ✅ | ✅ (runs in parallel) |
| **AI detection only** | — (extraction & verification skipped) | ✅ |

### Detection engines (pick one in Settings)

| Engine | What it is | Cost | Notes |
|--------|-----------|------|-------|
| **Local model** (default) | `desklib/ai-text-detector` (DeBERTa-v3, MIT) run offline via Transformers + PyTorch | Free | One-time model **and** runtime download, both installable from Settings → AI Detection; reproducible; no data leaves your machine. The default model has no documented low-false-positive threshold, so it reports at most "medium" until you calibrate it (see below) |
| **LLM judge** | Reuses your configured LLM provider (OpenAI/ChatGPT/Anthropic/Google/Azure) with an anti-false-positive rubric | LLM tokens | Uncalibrated, so it is **hard-capped at "medium"** — it can never raise a standalone "high" |
| **External API** | Pangram, GPTZero, Sapling or AssetFeed | Per-word $ (Sapling: per character; AssetFeed: credits) | Requires an API key **and** explicit consent (your manuscript text is sent to a third party) |

Pangram is called through its task API (create a task, poll for the result); its score is the fraction of the text it classifies as AI-written, and text it classifies as *AI-assisted* is reported separately rather than added to the score. A service model can be chosen by appending it to the service name, e.g. `--ai-detection-service pangram:<model>`.

AssetFeed supports English text only. Its overall score covers at most approximately
the first 3,000 words, not necessarily the full manuscript. It bills in credits;
the usage meter reports its USD cost as unknown rather than free.

The local model needs an inference runtime (`torch` + `transformers`) that is **not** bundled, to keep the desktop app small. Click **Install runtime** under Settings → AI Detection to fetch it on demand (installed into the app's data folder and used without a restart), or install it yourself with `pip install torch transformers`. The LLM-judge and External-API engines need no runtime. A detector needs roughly twice its download size plus 400 MB of free memory; if that is not free, it says so and does not run.

### Multi-detector compare (RAID-leaderboard-informed roster)

Beyond the default `desklib` model you can install **one or more** open-source detectors and run them **side-by-side**. Each detector's verdict is shown **on its own** — there is **no synthetic "ensemble truth"**; disagreement between detectors is surfaced as signal. Detectors are **installed on demand** (never bundled), and an **uninstalled detector abstains — it never reports a number**. Heavy Tier-2 metric/zero-shot detectors are listed for honesty but are **opt-in and not runnable in this build** (real size / RAM warnings are shown so you understand why).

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

Roster informed by the **[RAID benchmark (ACL 2024)](https://github.com/liamdugan/raid)** ([leaderboard](https://raid-bench.xyz/) · [paper](https://arxiv.org/abs/2405.07940)). In **Settings → AI Detection** you install/remove each detector (real size + license shown), run any subset, compare per-detector scores + per-sentence agreement, and **checkbox-export** only the detectors you select (MD / CSV / JSON). From the CLI:

```bash
academic-refchecker --list-detectors            # roster: installed vs. available
academic-refchecker --paper ./paper.pdf \
    --ai-detection local --ai-detection-consent \
    --detectors desklib,e5-small-lora           # only installed ones run
```

`refchecker-webui check` takes the same options. With `--paper-list` every paper of the list is scored.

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

### Usage & cost tracking

AI-detection work is metered in the same per-check token/$ badge under an **"AI-generated-text detection"** flow: the **local** model records the processed word count at **$0**; the **API** backends record words sent plus an estimated dollar cost; the **LLM-judge** records real input/output tokens and their cost.

### Graph 2nd-degree expansion

In the Graph tab, the 2nd-degree expansion has a **"Refs only"** vs **"+ AI-gen"** toggle. With "+ AI-gen", each expanded article also gets an AI-likelihood ring (red = high, amber = medium), estimated **locally from its abstract** (free, offline). Abstracts are short, so most come back `inconclusive` — this is an advisory signal, never a full-text analysis.

### Sources & credits

The detection engines build on these open-source projects and services:

- [`desklib/ai-text-detector-v1.01`](https://huggingface.co/desklib/ai-text-detector-v1.01) — DeBERTa-v3 detector (MIT), the bundled local model
- [`harshaneel/humanize`](https://github.com/harshaneel/humanize) — the `ai-check` forensic rubric (MIT) adapted for the LLM-judge prompt
- [`distil-labs/distil-ai-slop-detector`](https://github.com/distil-labs/distil-ai-slop-detector) — the "small quantized classifier in-app" concept (Apache-2.0)
- Zero-shot research: [Binoculars](https://github.com/ahans30/Binoculars) and [Fast-DetectGPT](https://github.com/baoguangsheng/fast-detect-gpt)
- API services: [Pangram](https://www.pangram.com), [GPTZero](https://gptzero.me), [Sapling](https://sapling.ai/ai-content-detector) and [AssetFeed](https://assetfeed.com/ai-content-detector) (English text, 50+ words)

On the reliability of detectors for academic/non-native-English text, see Liang et al., [arXiv:2304.02819](https://arxiv.org/abs/2304.02819).

---

## AI Marks & Chatbot Traces

> **Opt-in and advisory.** These checks look for things AI tools leave behind. They do not guess from writing style. A finding means a tool was probably used at that spot, which can be allowed (proofreading, translation). Finding nothing never means a person wrote the text.

**What can be checked**

| Check | What it finds | Limits |
|-------|---------------|--------|
| **Leftover chatbot text** (`--chatbot-traces`; always on together with AI-text detection) | Citation codes (`oaicite`, `contentReference`, `turn0search1`, `[cite_start]`), links with a chatbot's label (`utm_source=chatgpt.com`, also when the address is not printed), sentences such as "As an AI language model, I …", and unfilled blanks such as "[Insert your name]". Each is quoted exactly with its page. | Plain text search on your own computer, no model. Wording in quotation marks is counted but not reported. Blanks, and example sentences in papers about chatbots, are marked "can have another cause". Easily removed by the author. |
| **Content Credentials** ([C2PA](https://c2pa.org)) (`--provenance-metadata`) | Validates the signature on credentials in the PDF and in its JPEG pictures, names the signer (for example OpenAI, Adobe, Google or Claude) and says whether the file declares AI use. | "Signer confirmed" only if the certificate is on the C2PA trust list; otherwise the name is unconfirmed. Making a PDF removes credentials from PNG and other pictures. A credential describes a file or picture, not the text. Needs `c2pa-python` (below). |
| **OpenAI marks in pictures** (`--openai-provenance`) | Asks OpenAI's [Content Provenance API](https://developers.openai.com/api/docs/guides/content-provenance) whether the pictures in the PDF carry OpenAI's credential or its SynthID picture watermark. | **Sends the pictures to OpenAI, never the text.** Needs your own OpenAI key. At most 20 pictures of 128 pixels or more. Recognises OpenAI's marks only. |
| **SynthID-Text, your own keys** (`--watermark-profile`) | Tests the text for a [SynthID-Text](https://www.nature.com/articles/s41586-024-08025-4) watermark with a key profile **you supply**, and reports a p-value. For open models that you, or a collaborator who shares the keys, run with that watermark. | Says nothing about any hosted product. |
| **PDF metadata** (`--provenance-metadata`) | Which program made the PDF, and whether it names an AI tool. | Trivially removed or forged. |

**What cannot be checked, and why**

| Mark | Why not | Where to ask |
|------|---------|--------------|
| **Claude's text watermark** | Text from current Claude models carries an invisible watermark. Only Anthropic can read it. Its detector is in private preview for approved organisations, and how to call it is not published. | [How Claude marks content, with the access request](https://support.claude.com/en/articles/16266773-how-claude-marks-ai-generated-content) |
| **ChatGPT's text watermark** | OpenAI gives its text detector to approved research and academic organisations only. | [Provenance signals in OpenAI content](https://help.openai.com/en/articles/8912793-provenance-signals-in-content-processed-by-openai-tools) |
| **Gemini's text watermark (SynthID)** | Google's public SynthID Detector accepts pictures, video and audio, not text. | [SynthID Detector](https://synthid.com) |

RefChecker does not guess these services' addresses and does not offer a field to type in a result from them, because it could not verify such a result. It never adds, copies or removes a mark.

**Install the credential check.** Docker and the desktop app include it. For a pip install: `pip install 'academic-refchecker[webui,provenance]'`. Without it the check says that it could not run. The two C2PA trust lists that RefChecker ships come from the [C2PA conformance programme](https://github.com/c2pa-org/conformance-public) (CC BY 4.0).

**Reading a SynthID-Text result**

- `detected` — the text carries the watermark of *this key profile* (p below the profile's threshold, default 0.001, after correcting for the passages searched). This is statistical evidence about the text, not about who wrote it.
- `not_detected` — no watermark *for this key profile*. **This is not evidence the text was written by a person.** Most AI text carries no watermark RefChecker can test, and watermarks do not survive heavy editing, paraphrasing or translation.
- `not_checkable` — the test could not run (text too short, profile or tokenizer not available, runtime not installed). The reason is given; no verdict is implied.

Long documents are also scanned in 400-token windows, so a watermarked passage inside otherwise unmarked text can be found; the reported p-value is Bonferroni-corrected for those extra tests. Text extracted from a PDF is tokenised differently from the original (line breaks, hyphenation), which weakens the signal.

**Key profile**

```json
{
  "name": "my-lab-model",
  "tokenizer": "org/model-id",
  "keys": [654, 400, 836, 123, 340, 443, 597, 160, 57, 29],
  "ngram_len": 5,
  "context_history_size": 1024,
  "sampling_table_size": 65536,
  "sampling_table_seed": 0,
  "alpha": 0.001
}
```

`tokenizer` (the watermarked model's tokenizer), `keys` and `ngram_len` must match the generation settings exactly; the rest default to the reference values. Keys are stored with owner-only permissions and are never printed, exported or returned by the API. The test wraps the SynthID-Text reference implementation in `transformers`, so it needs the same optional runtime as the local AI-text detector (`pip install torch transformers`, or **Install runtime** in Settings).

**Using it**

```bash
# What can and cannot be checked, and which key profiles are stored
academic-refchecker --list-watermark-providers

# Chatbot traces, Content Credentials and PDF metadata, all on this computer
academic-refchecker --paper ./paper.pdf --chatbot-traces --provenance-metadata

# The same for every paper of a list, stored in the report
academic-refchecker --paper-list papers.txt --chatbot-traces --report-file report.json

# Also ask OpenAI about the pictures (uses OPENAI_API_KEY unless a key is given)
academic-refchecker --paper ./paper.pdf --openai-provenance

# Store a key profile, then use it by name (or pass the file path directly)
academic-refchecker --save-watermark-profile ./my-lab-model.json
academic-refchecker --paper ./paper.pdf --watermark-profile my-lab-model --json
```

`refchecker-webui check` takes the same options. In the JSON report of `academic-refchecker` the results are in the entry of the
paper under `papers`, as `watermark` and `ai_detection`; `refchecker-webui check --json` has them at the top level. A JSONL
report ends with one line per paper (`"record_type": "ai_checks"`), a text report has a section, and a research export keeps
them in `PREFIX.papers.jsonl`. CSV and RIS reports hold references only.

In the web UI: **Settings → AI Detection → AI marks & chatbot traces**. The result has its own panel in each check, is stored with the check, and is in the Markdown / HTML / PDF / DOCX exports (single and batch) and in the CLI `--json` output as `watermark`. Over the API, `/api/check` and the batch endpoints take `chatbot_traces`, `provenance_metadata`, `openai_provenance` with `openai_provenance_api_key`, and `watermark_profile` (the name of a profile stored on the server; in multi-user mode only admins can add or remove profiles).

---

## Bulk Checking

### Web UI

Upload multiple files or a ZIP archive to check up to 1000 papers in a single batch. Alternatively, paste a list of URLs or ArXiv IDs (one per line). Batches track progress per paper and appear as a group in the history sidebar.

Supported file types: **PDF, TXT, TEX, BIB, BBL, ZIP**.

### CLI

Create a text file with one paper per line (ArXiv IDs, URLs, or local file paths):

```text
1706.03762
https://openreview.net/pdf?id=ZG3RaNIsO8
paper/local_sample.bib
/path/to/paper.pdf
```

Then run:

```bash
academic-refchecker --paper-list papers.txt --report-file bulk_report.json
```

The report includes per-paper rollups and a cross-paper summary with flagged reference counts. If a run is stopped, run the
same command again: what was checked before the stop, also within an unfinished paper, is not checked twice.

### Research-scale audits

To audit a corpus for fabricated references, add `--research-export PREFIX`. The list may then mix
arXiv ids, DOIs, PMIDs, PMCIDs, OpenAlex ids, files and directories. DOI, PMID and PMCID papers are
read from structured reference lists (PubMed Central XML, Crossref deposits) instead of PDFs.

```bash
academic-refchecker --paper-list corpus.csv --no-llm --research-export out/audit --validation-sample 200 --seed 1
```

If you already have the reference lists, put them in the CSV, one citation per row with its source and
retrieval date: see [Your own reference lists](docs/RESEARCH.md#your-own-reference-lists).

This writes one row per reference (JSONL and CSV) with a `verified` / `not_found` / `indeterminate`
outcome and the sources queried, per-paper and per-venue/year summaries, a run manifest, and a
blinded sheet for manual validation. An interrupted run resumes when the same command is run again, also within an unfinished paper;
add `--retry-indeterminate` to re-check only the references a source could not answer for
(`--retry-sources semantic_scholar` to limit it to one source). For unmatched references the export
also records what is actually published at the cited journal, volume and page.
`--no-llm` guarantees no LLM calls. See [docs/RESEARCH.md](docs/RESEARCH.md) for the workflow, the
schema and the caveats.

---

## OpenReview Integration

Scan all accepted (or submitted) papers for an OpenReview venue in one command:

```bash
# Scan accepted papers
academic-refchecker --openreview iclr2024 --report-file report.json

# Scan all public submissions instead
academic-refchecker --openreview iclr2024 --openreview-status submitted --report-file report.json
```

**Supported venues:** ICLR, ICML, AISTATS, UAI, and CoRL.

Use shorthands like `iclr2024`, `icml2025`, `aistats2025`, `uai2025`, or `corl2025`.

The command fetches the paper list from OpenReview, writes it to `output/openreview_<venue>_<status>.txt` by default, and then runs a bulk scan. Use `--openreview-list-only` to generate the list without running verification, and `--openreview-output-file` to choose the output path. The structured report includes per-paper rollups with flagged record counts and error-type distributions, making it easy to triage an entire conference for citation problems.

---

## Output & Reports

### Result Types

| Type | Description | Examples |
|------|-------------|----------|
| ❌ **Error** | Critical issues needing correction | Author/title/DOI mismatches, incorrect ArXiv IDs |
| ⚠️ **Warning** | Minor issues to review | Year differences, venue variations |
| ℹ️ **Suggestion** | Recommended improvements | Add missing ArXiv/DOI URLs |
| ❓ **Unverified** | Could not verify against any source | Rare publications, preprints |
| 🚩 **Hallucination** | Likely fabricated reference | Unverifiable with rich metadata, identifier conflicts |

### Benchmarking against labelled references

To measure accuracy on a labelled set of real and fabricated references (for example
[HALLMARK](https://github.com/rpatrik96/hallmark), [CiteAudit](https://github.com/shiiiikw/CiteAudit) or
the [Badalova & Mayr](https://doi.org/10.5281/zenodo.23236264) set), use `--benchmark`. Every row goes through the
same extraction and verification code as a normal check; add `--llm-provider` to include the LLM stages.

```bash
academic-refchecker --benchmark dev_public.jsonl --benchmark-group-column hallucination_type \
    --benchmark-sample 250 --benchmark-output runs/hallmark
```

Rows need a label column (`label`, `manual_label` or `GT` are auto-detected; map other vocabularies with
`--benchmark-fabricated-values`) and either structured fields (`title`, `author(s)`, `year`, `venue`/`journal`/
`booktitle`, `doi`, `url`, optionally nested under `fields`) or a raw citation string (`reference`, `citation`,
`raw_text`, or `--benchmark-text-column`).

The summary reports TP/FP/FN/TN, precision, recall and false-positive rate with 95% Wilson intervals under three
decision rules, plus false positives by error type and by the source that answered:

| Rule | A reference counts as flagged when… |
|------|--------------------------------------|
| `strict` | any error is reported, including "could not verify" |
| `identity` | the work was not found, or the hallucination policy says LIKELY (year/venue/URL drift on a found work is not flagged) |
| `hallucination` | the hallucination policy says LIKELY |

A reference that was not found while a source was rate-limited or down is reported as **indeterminate** and left
out of the rates — a failed lookup is not evidence of fabrication. `--benchmark-max-failed-sources N` trusts a
"not found" when at most N sources failed. Re-running with the same `--benchmark-output` resumes and retries
only the indeterminate rows.

The repository has a small public [regression set](tests/fixtures/detection_regression/README.md) of correct, altered and
invented references in this format. It is run before every release and shows whether a change lost a detection. It is too small
and too hand-picked to give an accuracy figure.

### Structured Reports

Write machine-readable reports with `--report-file` and `--report-format`:

```bash
academic-refchecker --paper 1706.03762 --report-file report.json --report-format json

# Verifier-corrected entries as RIS, for Zotero / EndNote / Mendeley import
academic-refchecker --paper 1706.03762 --report-file corrected.ris --report-format ris
```

In the Web UI the same corrected entries can be added to a running Zotero with
**Export → Send to Zotero (one-click)**; see [docs/FEATURES.md](docs/FEATURES.md#share--export).

<details>
<summary>Example JSON report structure</summary>

```json
{
  "generated_at": "2026-03-15T19:50:52Z",
  "summary": {
    "total_papers_processed": 1,
    "total_references_processed": 7,
    "total_errors_found": 2,
    "total_warnings_found": 2,
    "total_unverified_refs": 4,
    "flagged_records": 3,
    "flagged_papers": 1
  },
  "papers": [
    {
      "source_paper_id": "local_hallucination_7ref_sample",
      "source_title": "Hallucination 7Ref Sample",
      "total_records": 6,
      "flagged_records": 3,
      "max_flag_level": "high",
      "error_type_counts": { "unverified": 3, "multiple": 2, "year (v1 vs v2 update)": 1 },
      "reason_counts": { "unverified": 3, "web_search_not_found": 3 }
    }
  ],
  "records": [
    {
      "ref_title": "Deep Residual Learning for Image Recognition",
      "ref_authors_cited": "Jian He, Xiangyu Zhang, Shaoqing Ren, Jian Sun",
      "ref_authors_correct": "Kaiming He, Xiangyu Zhang, Shaoqing Ren, Jian Sun",
      "error_type": "multiple",
      "error_details": "- First author mismatch ...\n- Year mismatch ...",
      "ref_corrected_bibtex": "@inproceedings{he2016resnet, ... year = {2015} ...}",
      "hallucination_assessment": { "verdict": "UNLIKELY", "explanation": "..." }
    }
  ]
}
```

</details>

<details>
<summary>CLI output examples</summary>

```
❌ Error: First author mismatch: cited 'Jian He', actual 'Kaiming He'
❌ Error: DOI mismatch: cited '10.5555/3295222.3295349', actual '10.48550/arXiv.1706.03762'
⚠️ Warning: Year mismatch: cited '2019', actual '2018'
ℹ️ Suggestion: Add ArXiv URL https://arxiv.org/abs/1706.03762
❓ Could not verify: Llama guard (M. A. Research, 2024)
🚩 Hallucination assessment: LIKELY — no matching paper found in academic databases
```

</details>

Each report record includes the original reference, error details, corrected metadata (BibTeX, plain text, bibitem), verified URLs, and hallucination assessment when applicable.

---

## Deployment

### Docker

Pre-built multi-architecture images are published to GitHub Container Registry on every release.

```bash
# Quick start
docker run -p 8000:8000 ghcr.io/markrussinovich/refchecker:latest

# With LLM API key (recommended)
docker run -p 8000:8000 -e ANTHROPIC_API_KEY=your_key ghcr.io/markrussinovich/refchecker:latest

# Persistent data
docker run -p 8000:8000 \
  -e ANTHROPIC_API_KEY=your_key \
  -v refchecker-data:/app/data \
  ghcr.io/markrussinovich/refchecker:latest
```

Other LLM providers:

```bash
docker run -p 8000:8000 -e OPENAI_API_KEY=your_key ghcr.io/markrussinovich/refchecker:latest
docker run -p 8000:8000 -e GOOGLE_API_KEY=your_key ghcr.io/markrussinovich/refchecker:latest
```

#### Docker Compose

```bash
git clone https://github.com/markrussinovich/refchecker.git && cd refchecker
cp .env.example .env   # Add your API keys
docker compose up -d
```

```bash
docker compose logs -f    # View logs
docker compose down       # Stop
docker compose pull       # Update to latest
```

| Tag | Description | Arch | Size |
|-----|-------------|------|------|
| `latest` | Latest stable release | amd64, arm64 | ~800MB |
| `X.Y.Z` | Specific version (e.g., `2.0.18`) | amd64, arm64 | ~800MB |

### Multi-User Server (OAuth)

By default, RefChecker runs in **single-user mode** — no login required, and every request runs as a built-in local admin. Multi-user mode is **opt-in**: it turns on only when you both set `REFCHECKER_MULTIUSER=true` **and** configure at least one OAuth provider's client ID and secret (Google, GitHub, or Microsoft). Setting the flag alone — with no provider credentials — leaves the app in single-user mode and shows no login screen. Once at least one provider is configured, the Web UI gates behind a login page that renders a sign-in button **only** for the providers the server reports at `/api/auth/providers`, and every API route requires a valid session.

If the server has LLM provider environment variables such as `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GOOGLE_API_KEY`, or `AZURE_OPENAI_API_KEY`, the Web UI exposes those providers as selectable server-environment configs without revealing the secret. Users can still enter their own keys to override the server key for their browser session; user-entered keys are stored in the **browser's `localStorage`** and sent per-request — never stored on the server.

#### 1. Generate a JWT Secret Key

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

#### 2. Register an OAuth Application

Configure **at least one** provider:

| Provider | Registration URL | Callback URL |
|----------|-----------------|--------------|
| **Google** | [Google Cloud Console](https://console.cloud.google.com/apis/credentials) | `https://<domain>/api/auth/callback/google` |
| **GitHub** | [GitHub Developer Settings](https://github.com/settings/developers) | `https://<domain>/api/auth/callback/github` |
| **Microsoft** | [Azure App Registrations](https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps) | `https://<domain>/api/auth/callback/microsoft` |

#### 3. Configure Environment Variables

```bash
cp .env.example .env
```

```ini
REFCHECKER_MULTIUSER=true
JWT_SECRET_KEY=<output from step 1>
SITE_URL=https://<your-domain>
HTTPS_ONLY=true

# At least one OAuth provider — only providers whose ID *and* secret are set
# appear as login buttons. Microsoft uses the MS_* prefix.
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...

GITHUB_CLIENT_ID=...
GITHUB_CLIENT_SECRET=...

MS_CLIENT_ID=...
MS_CLIENT_SECRET=...

# Optional — by default the callback URL is derived from SITE_URL as
# <SITE_URL>/api/auth/callback/{google,github,microsoft}. Override per provider
# only if you registered a different redirect URI:
# GOOGLE_REDIRECT_URI=https://<your-domain>/api/auth/callback/google
# GITHUB_REDIRECT_URI=https://<your-domain>/api/auth/callback/github
# MS_REDIRECT_URI=https://<your-domain>/api/auth/callback/microsoft

# Optional
REFCHECKER_ADMINS=github:you  # comma-separated; first sign-in is auto-admin
MAX_CHECKS_PER_USER=3         # max concurrent checks per user (default: 3)
```

#### 4. Launch

```bash
docker compose up -d
```

Or without Docker:

```bash
pip install "academic-refchecker[llm,webui]"
REFCHECKER_MULTIUSER=true JWT_SECRET_KEY=<secret> GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... \
  refchecker-webui --port 8000
```

Verify:

```bash
curl http://localhost:8000/api/auth/providers
# {"providers":["google","github"]}
```

**Notes:**

- The first user to sign in is automatically admin. Add more via `REFCHECKER_ADMINS`.
- Each user may run up to `MAX_CHECKS_PER_USER` concurrent checks (default 3). The 4th returns HTTP 429.
- The CLI is unaffected — `academic-refchecker` works without any auth configuration.
- Place the server behind a TLS-terminating reverse proxy (nginx, Caddy) for HTTPS.

### Deploy to Render

RefChecker includes a [`render.yaml`](render.yaml) Blueprint for one-click deployment to [Render](https://render.com):

1. Fork this repo (or connect your own copy).
2. On Render, click **New +** → **Blueprint** → select the repo.
3. Render reads `render.yaml` and creates the service with a persistent disk.
4. Set environment variables in the Render dashboard (**Environment** tab):
   - `SITE_URL` — your public URL **including `https://`** (must match exactly — OAuth fails otherwise).
   - `HTTPS_ONLY=true` for production.
   - `REFCHECKER_DATA_DIR=/data` (matches the persistent disk mount).
   - At least one OAuth provider's `CLIENT_ID` / `CLIENT_SECRET`.
5. Register each provider's callback URL as `https://<your-url>/api/auth/callback/{google,github,microsoft}`.

> **Note:** The persistent disk at `/data` stores the SQLite database and uploaded files, so data survives redeployments. For other PaaS hosts (Railway, Fly.io), the same Docker image works — set `PORT`, `REFCHECKER_DATA_DIR`, and the auth env vars.

#### Local Semantic Scholar database on a server

Reference verification is far faster against a local Semantic Scholar DB than
against the remote S2 API. When `REFCHECKER_DB_PATH` (or
`REFCHECKER_DATABASE_DIRECTORY`) points at a location that does not contain the
DB yet, the server starts a full bootstrap download in the background and then
keeps it current with incremental refreshes. Until that first build finishes,
checks fall back to the remote S2 API and are correspondingly slower.

| Variable | Default | Purpose |
|----------|---------|---------|
| `REFCHECKER_DB_PATH` | *(unset)* | Path to `semantic_scholar.db` (or a directory containing local DBs). Setting it opts the deployment into local lookups. |
| `SEMANTIC_SCHOLAR_API_KEY` | *(unset)* | Required for the S2 datasets API used to build/refresh the local DB. |
| `REFCHECKER_DB_REFRESH_INTERVAL_HOURS` | `24` | How often to refresh local DBs. `0` refreshes once per process start only. |
| `REFCHECKER_DB_AUTO_BOOTSTRAP` | `true` | Set `false` to never auto-download a missing DB (admin UI download still works). |
| `REFCHECKER_S2_MIN_FREE_GB` | `95` | Refuse to start a bootstrap download without at least this much free disk. |
| `REFCHECKER_S2_KEEP_ARCHIVES` | `false` | Keep the downloaded `.gz` dataset shards after they are ingested (needs tens of GB extra). |

Size the disk for the database plus real working room (~150 GB for the ~90 GB
slim DB). The downloader ingests one compressed shard at a time and deletes it,
so the full compressed dataset never has to sit on the disk alongside the
database; it also stops before filling the volume, because SQLite fails hard
(and can leave the DB unusable) on a full disk. Budget well beyond the database
size: incremental updates rewrite rows in place, so a diff needs free space to
land before the superseded pages are released. A volume sized to just fit the
database will refuse to apply updates and leave the snapshot frozen.

Admins can confirm what a deployment is actually using at any time:

```bash
curl -s https://<your-url>/api/databases/status -H "Cookie: <admin session>"
# {"using_local_s2": true, "databases": [{"database": "s2", "exists": true,
#   "snapshot": "2026-01-20", "size_bytes": 91234567890, "last_refresh": {...}}], ...}
```

`using_local_s2: false` means every reference lookup is going to the remote API —
check that the disk has room, that `SEMANTIC_SCHOLAR_API_KEY` is set, and read
`last_refresh.detail` for the failure reason.

A build that is killed mid-download (deploy, restart, OOM) strands a multi-GB
staging directory on the data disk; enough of those fill the disk and break
SQLite. The server sweeps those orphaned directories on startup, in the
background so a slow disk can't delay the health check.

---

## Configuration

### LLM Providers

LLM-powered extraction improves accuracy with complex bibliographies. Hallucination detection is configured separately so you can use one model for extraction and another, web-search-capable model for deep hallucination checks.

| Provider | Env Variable | Example Model |
|----------|--------------|---------------|
| Anthropic | `ANTHROPIC_API_KEY` | `claude-sonnet-4-6` |
| OpenAI | `OPENAI_API_KEY` | `gpt-6-luna` |
| ChatGPT | Browser sign-in (no API key) | Account model catalog |
| Google | `GOOGLE_API_KEY` | `gemini-3.1-flash-lite` |
| Azure | `AZURE_OPENAI_API_KEY` | your deployment name |
| vLLM | (local) | `meta-llama/Llama-3.3-70B-Instruct` |

When running the Web UI, provider keys present in the server environment are added automatically as selectable LLM configurations in both single-user and multi-user mode. The key value is not returned to the browser; users can still enter a browser/session key to override the server environment key for their own run.

```bash
export ANTHROPIC_API_KEY=your_key
academic-refchecker --paper 1706.03762 --llm-provider anthropic

academic-refchecker --paper paper.pdf --llm-provider openai --llm-model gpt-6-luna
academic-refchecker --paper paper.pdf --llm-provider vllm --llm-model meta-llama/Llama-3.3-70B-Instruct

# Use one model for extraction and another for hallucination checks
academic-refchecker --paper paper.pdf \
  --llm-provider vllm --llm-model meta-llama/Llama-3.3-70B-Instruct \
  --hallucination-provider anthropic --hallucination-model claude-sonnet-4-6
```

**Choosing a model.** Model ids are not restricted to a built-in list: any id the provider serves can be passed to `--llm-model` / `--hallucination-model` or typed in the Web UI, including models released after this version of RefChecker. To see what a key can use right now, ask the provider:

```bash
academic-refchecker --list-models anthropic      # one provider
academic-refchecker --list-models                # --llm-provider if given, else every provider with a key
refchecker-webui check --list-models openai --json
```

The Web UI model field shows the same list (newest first, searchable, with a **Refresh** button) and labels it **Live list** or **Fallback list**; the fallback is a short built-in list used only when the provider cannot be queried. If a model rejects an optional request parameter such as `temperature` or `max_tokens`, RefChecker retries once without it and remembers that for the rest of the session. Azure uses API version `2024-10-21` unless `AZURE_OPENAI_API_VERSION` is set.

Hallucination-capable providers are OpenAI, ChatGPT, Anthropic, Google, Azure, and LiteLLM. ChatGPT login is available for local, single-user installations and uses the signed-in user's eligible ChatGPT plan through OpenAI's Responses API. vLLM can extract references but cannot perform live web search, so pair it with `--hallucination-provider` when you want hallucination checks.

#### Local Models (vLLM)

Run an OpenAI-compatible vLLM server for local inference:

```bash
pip install "academic-refchecker[vllm]"
python scripts/start_vllm_server.py --model meta-llama/Llama-3.3-70B-Instruct --port 8001
academic-refchecker --paper paper.pdf --llm-provider vllm --llm-endpoint http://localhost:8001/v1
```

### Environment Variables

```bash
# LLM
export REFCHECKER_LLM_PROVIDER=anthropic
export ANTHROPIC_API_KEY=your_key           # Also: OPENAI_API_KEY, GOOGLE_API_KEY
export OPENAI_CHAT_ENDPOINT=https://host/v1 # OpenAI-compatible server for the key in OPENAI_API_KEY
export REFCHECKER_EXTRACTION_MODE=llm-only  # Read BibTeX and LaTeX lists with the LLM (default: cascade, parser first)

# Performance
export SEMANTIC_SCHOLAR_API_KEY=your_key    # Higher rate limits / faster verification
```

---

## Local Database

For offline verification or faster processing:

```bash
python scripts/download_db.py \
  --field "computer science" \
  --start-year 2020 --end-year 2024

academic-refchecker --paper paper.pdf --s2-db semantic_scholar_db/semantic_scholar.db
academic-refchecker --paper paper.pdf --database-dir /path/to/local-db-folder
academic-refchecker --database-dir /path/to/local-db-folder --update-databases
academic-refchecker --database-dir /path/to/local-db-folder --update-databases --openalex-min-year 2020
```

`--update-databases` now refreshes local S2, DBLP, and OpenAlex databases when those paths are configured.
DBLP follows Hallucinator's offline-dump approach by downloading and parsing `dblp.xml.gz`, while OpenAlex follows Hallucinator's S3 snapshot model and can be scoped with `--openalex-since` or `--openalex-min-year` to avoid a full build.
CrossRef remains API-first; RefChecker will still use live CrossRef lookups, but offline CrossRef population is not automated yet.

When the Web UI has local databases configured, it scans `REFCHECKER_DATABASE_DIRECTORY` for well-formed DB names (`semantic_scholar.db`, `openalex.db`, `crossref.db`, `dblp.db`) and schedules asynchronous background refresh tasks for discovered DBs.
Background refresh uses the bundled local database updater for discovered S2, DBLP, and OpenAlex files.
The downloader also writes a `latest_snapshot.txt` file next to the SQLite database for operator visibility, while the Web UI shows the current snapshot from the database metadata in the settings panel.

---

## Documentation

Detailed project documentation lives under [docs/README.md](docs/README.md):

- [The paper: *Phantom References*](docs/PAPER.md) — the venue-scale scan RefChecker
  was built for, what it found, and how to reproduce it.
- [Feature guide & access-method matrix](docs/FEATURES.md) — per-feature guides
  across web / desktop / CLI / API, with CLI usage examples that match
  `refchecker-webui check --help`.
- [Multi-user & Teams setup](docs/MULTIUSER.md) — enable accounts, Teams, and
  presence from the in-app form (hot-reload) or via environment variables.
- [Citation check](docs/CITATION_CHECK.md), [full-text finder](docs/FULLTEXT_FINDER.md),
  [dataset curator](docs/DATASET_CURATOR.md) and
  [kinds of references](docs/REFERENCE-KINDS.md).
- [Design system](docs/DESIGN_SYSTEM.md) — how the interface is built.
- [Web UI guide](docs/web-ui.md) and [Testing guide](docs/testing.md).

---

## Testing

Unit, integration, and end-to-end tests for the Python core, and component tests for the web interface.

```bash
pytest tests/                    # All tests
pytest tests/unit/              # Unit only
pytest tests/e2e/               # End-to-end (Playwright)
pytest --cov=src tests/         # With coverage
(cd web-ui && npx vitest run)  # Web interface
make clean                      # Remove generated local artifacts (logs, debug output, cache, build files)
```

See [tests/README.md](tests/README.md) for details.

---

## License

MIT License — see [LICENSE](LICENSE).

Glass effects use [glisse](https://github.com/0kzh/glisse) by Kelvin Zhang (MIT). The design review
method is adapted from [unslop](https://github.com/heydamir/unslop) by Damir Sokolovsky (CC BY 4.0).
