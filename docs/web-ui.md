# RefChecker Web UI

This guide is the canonical reference for the Web UI.

## Overview

The Web UI provides a real-time interface for checking references in single papers and batches. It includes history, exports, per-reference diagnostics, split LLM configuration for extraction and hallucination checks, and hosted multi-user support.

## Extraction Behavior

- If an extraction LLM provider is configured, RefChecker uses it for higher-quality extraction from PDFs and unusual bibliography formats.
- If no extraction LLM is configured, PDF extraction can fall back to GROBID.
- Hallucination checks use a separate hallucination LLM selection when one is configured. The hallucination provider must be web-search capable: OpenAI, ChatGPT, Anthropic, Google, Azure, or LiteLLM.
- Local vLLM can be selected for extraction, but it is not offered for hallucination checks because local models cannot perform live web search.

- **Reference Extraction** in Settings decides who reads BibTeX files and LaTeX reference lists: *Cascade* uses the parser first, *LLM only* asks the extraction model. The command line and bulk runs take the same choice from `REFCHECKER_EXTRACTION_MODE` (`cascade` or `llm-only`).
- A setting that an environment variable fixes (`REFCHECKER_CACHE_DIR`, `REFCHECKER_DB_PATH`, `SEMANTIC_SCHOLAR_API_KEY`, `PAPERCLIP_API_KEY`) cannot be changed in Settings; the page names the variable.
- An `OPENAI_CHAT_ENDPOINT` in the environment is used with the key in the environment only. A key entered in Settings goes to the endpoint of its own configuration, or to OpenAI.

GROBID details:

- default endpoint: `http://localhost:8070`
- override with `GROBID_URL`
- when Docker is available, RefChecker can auto-start `lfoppiano/grobid:0.8.2`

## Quick Start

### Option 1: Installed Package

```bash
pip install academic-refchecker[webui]
refchecker-webui
```

Open `http://localhost:8000` in your browser.

Recommended when you also want LLM extraction and hallucination checks:

```bash
pip install academic-refchecker[llm,webui]
```

Useful flags:

```bash
refchecker-webui --port 8080
refchecker-webui --host 0.0.0.0
refchecker-webui --database-dir /path/to/local-db-folder
```

### Option 2: Development Mode

Prerequisites:

- Python 3.11+
- Node.js 22.12+ (22.x, 24.x, or 26+)
- npm

```bash
pip install -e ".[llm,webui]"
cd web-ui
npm install
npm start
```

This starts the backend on `http://localhost:8000` and the Vite frontend on `http://localhost:5173`.

To run the servers separately:

```bash
# Terminal 1
python -m uvicorn backend.main:app --reload --port 8000

# Terminal 2
cd web-ui
npm run dev
```

## Features

- Real-time progress updates over WebSockets
- ArXiv IDs/URLs, file uploads, and bulk ZIP or multi-file workflows
- History sidebar with rename and deletion controls; “Check again” on a check started from a URL or ArXiv ID
- Export as Markdown, plain text, or BibTeX
- Per-reference links to Semantic Scholar, DOI, and ArXiv
- API-backed verification via Semantic Scholar, OpenAlex, CrossRef, DBLP, and ACL Anthology
- Optional local/offline databases via `semantic_scholar.db`, `openalex.db`, `crossref.db`, `dblp.db`, and `acl_anthology.db`
- Light, dark and system theme, a "Reduce transparency" setting, and hosted multi-user mode. See [DESIGN_SYSTEM.md](DESIGN_SYSTEM.md) for how the interface is built
- Separate extraction and hallucination LLM selectors with per-config API keys
- Checked-paper author cards below the paper title, including when opening a
  paper from a batch or history. Authors are resolved from an indexed work by
  DOI/arXiv identifier or an unambiguous normalized title match and persisted
  with the check. Hover over a name for the same cards used for cited
  authors: affiliations, publication/citation counts, h-index, i10-index, and
  profile links when available. Google Scholar links are name searches, not
  verified Google Scholar profiles; metrics come from Semantic Scholar or
  OpenAlex, not Google Scholar. Unknown/unindexed papers show an explicit
  unavailable state instead of guessed authors. This display-only enrichment
  does not change bulk, CLI, or WebUI reference verdicts.
  Cards stay open only while the pointer is over the name or the card; they
  cannot be pinned. Clicking a linked author name opens its profile page.
  The link's hover hint disappears while the author card is visible.
  For arXiv inputs, arXiv metadata supplies the author list if Semantic Scholar
  is unavailable or has not indexed the paper yet; author profiles are
  resolved using each author's name and the paper title.

The owned-check endpoint `GET /api/check/{check_id}/authors` returns the paper's
resolved author metadata and preloaded profiles. Profiles are fetched when the
paper's author list loads, with at most three simultaneous author lookups,
through the same profile APIs used for cited authors. The full card data is
persisted with the check and reused for six hours, including after a backend
restart; older cached author lists are upgraded automatically. Missing profiles
are cached too, so hover does not repeatedly query an unavailable author.

## Input Modes

Reference cards include **Original reference (as extracted)** for new checks,
so expanded/verified author lists and formatted corrections do not obscure
the citation being checked. Older saved checks without this snapshot still
show the incorrect field on each error's **cited:** line; their full original
citation requires opening the source paper or running the check again.
**View bibliography entry in paper** opens the checked document and highlights
the extracted entry, falling back to its title when source formatting differs.
It also works for older checks without an original-citation snapshot.
Citation **Context**, followed by **View bibliography entry in paper**, appears
in a separate **In this paper** section with a divider above **Verification**.
Missing context shows a **Context warning** in that section. This is a
presentation notice, not a verification verdict: missing extracted context
does not prove the reference was unused and does not change verdict counts.
Use **Citation integrity** to check for uncited entries; it abstains when
citation parsing has insufficient coverage or the scheme is unclear.
Cross-check warnings are consolidated into one explanation while retaining
all distinct previous metadata values, including different venue strings.
Venue hover cards close after leaving the venue/card surface; their native
hover hints are hidden while either a profile or unavailable-data card is open.
OpenReview human-verification pages are not accepted as paper metadata,
including previously cached challenge headings. When metadata lookup is
blocked, direct-PDF checks use the downloaded PDF's title instead.

### ChatGPT Account Sign-In

Multi-user authentication can offer **Continue with ChatGPT** alongside Google,
GitHub, and Microsoft. Configure it in **Settings → Accounts → Enable accounts
& Teams**, or set `CHATGPT_CLIENT_ID`, optional `CHATGPT_CLIENT_SECRET` (if
issued), and optional `CHATGPT_REDIRECT_URI` in the server environment. Register
the callback `<SITE_URL>/api/auth/callback/chatgpt` with OpenAI and use HTTPS
with `HTTPS_ONLY=true` in production.

An identity-only client registered/approved by OpenAI for your deployment is
required. OpenAI currently describes website sign-in as a selected-partner
trial; adding this provider does not register or approve the deployment.
See [OpenAI's sign-in quickstart](https://developers.openai.com/siwc/quickstart).
Without a configured client ID, the login option is not advertised.

This flow requests only `openid profile email`, verifies the signed ID token
(issuer, audience, expiry, nonce, subject), binds the callback to the initiating
browser, and creates the normal RefChecker session. A verified email is
required for account linking. OpenAI tokens are not persisted. This login
does **not** connect a ChatGPT subscription or authorize AI requests; the
separate ChatGPT connection in LLM settings continues to handle plan usage.

### Single Paper

- enter an ArXiv ID or URL
- upload a PDF, LaTeX source, plain text file, or bibliography file

### Bulk Checking

- upload multiple files at once
- upload a ZIP containing supported paper files
- assign an optional batch label for history organization

### Research export and benchmark

The web UI and the desktop app run the CLI's research mode and benchmark
through the same shared core (`refchecker.core.research_cli` and
`refchecker.core.benchmark`), so results match `academic-refchecker
--research-export` and `--benchmark` for the same input and options. See
[RESEARCH.md](RESEARCH.md#in-the-web-ui-and-desktop-app) for the workflow.

- **Bulk → Research export**: paste identifiers/URLs or upload a CSV/TXT/TSV
  paper list, or a CSV with [your own reference lists](RESEARCH.md#your-own-reference-lists); options match the CLI (no-LLM, structured sources, not-found
  minimum sources, **Sources that count toward K** (`--not-found-sources`, a
  comma-separated list such as `crossref,openalex,pubmed`; it needs a minimum
  above 0), sample N + stratify column + seed, retry failed, **Retry
  indeterminate references** (`--retry-indeterminate`) with **Only where
  these sources failed** (`--retry-sources`), **Semantic Scholar
  requests per second** (`--s2-rps`) and **attempts per request**
  (`--s2-max-attempts`), **Show progress only** (`--progress-only`: no counts of what was found until you press
  **Show findings**; the files are complete), contact e-mail, NCBI key). The resume controls
  also offer **Retry indeterminate references** and **Only where these
  sources failed**, including for a finished run. The contact e-mail and NCBI key are used for that run
  only and never stored or returned.
- **Sidebar → Research & Benchmark** lists your runs with live progress, Stop /
  Resume / Delete, downloads for every export file, **Make validation sheet**
  and **Score rater sheets** (precision and false-omission rate with Wilson
  95% intervals, Cohen's/Fleiss' kappa). Flags are candidates for manual
  review, not findings.
- **Benchmark** tab: upload a labelled CSV/JSONL/JSON file, override the
  detected label/text/group columns and fabricated values, set sample size,
  seed and max failed sources, run with live progress and Stop, then read the
  confusion matrix and precision/recall/FPR per rule and per group, and
  download `results.jsonl` / `summary.json`.

Runs are stored under the app's data directory and, in multi-user mode, are
visible only to the user who started them; each run uses that user's own LLM
and Semantic Scholar keys, resolved as for a normal check. Server paper lists
accept identifiers and URLs only (no local paths).

## Verification Sources

API-backed lookups:

- Semantic Scholar API
- OpenAlex API
- CrossRef API
- DBLP API
- ACL Anthology API

Local/offline databases:

- `semantic_scholar.db`
- `openalex.db`
- `crossref.db`
- `dblp.db`
- `acl_anthology.db`

When a local database is present, the Web UI uses it first and falls back to the corresponding APIs when necessary.

## Configuration

### Environment Variables

LLM providers are optional for extraction but required for deep hallucination checks. The UI stores an extraction selection and a hallucination selection separately in the browser. Extraction may use OpenAI, ChatGPT, Anthropic, Google, Azure, or vLLM. Hallucination checks only use OpenAI, ChatGPT, Anthropic, Google, or Azure. In a local single-user installation, choose **ChatGPT account** and then **Continue with ChatGPT** to use an eligible ChatGPT plan without supplying an API key.

```bash
export ANTHROPIC_API_KEY=your_key_here
# or
export OPENAI_API_KEY=your_key_here
# or
export GOOGLE_API_KEY=your_key_here
```

Saved LLM configurations include provider, model, optional endpoint, and API key state. When LLM provider keys are present in the server environment, the Web UI shows those providers as selectable server-environment configs and uses the server-side key without returning the secret to the browser. In single-user mode, user-entered API keys may be stored server-side in the local SQLite settings database. In multi-user mode, user-entered keys stay in the browser and are sent with each request; the server stores per-user configuration metadata but not browser-only keys.

For a run, the Web UI sends both:

- `llm_config_id` / `llm_provider` / `llm_model` for extraction
- `hallucination_config_id` / `hallucination_provider` / `hallucination_model` for hallucination checks

If no separate hallucination selection is available, the UI falls back to the selected extraction configuration only when that provider is hallucination-capable.

Optional configuration:

```bash
export GROBID_URL=http://localhost:8070
```

The Semantic Scholar API key is entered in the UI settings panel. In multi-user mode it is kept in the encrypted browser key cache when browser crypto APIs are available and is not stored on the server. In single-user mode it is stored encrypted in the local RefChecker database.

### Local Database Directory

Single-user mode exposes a `Local Database Directory` field in Settings. Point it at a folder containing any combination of:

- `semantic_scholar.db`
- `openalex.db`
- `crossref.db`
- `dblp.db`
- `acl_anthology.db`

You can also configure the same directory when starting the server:

```bash
refchecker-webui --database-dir /path/to/local-db-folder
```

The setting accepts a directory and still tolerates a direct `semantic_scholar.db` path for backward compatibility, but the directory form is what enables multi-database discovery.

Build or refresh local databases with the CLI updater:

```bash
academic-refchecker --database-dir /path/to/local-db-folder --update-databases
academic-refchecker --database-dir /path/to/local-db-folder --update-databases --openalex-min-year 2020
```

The Web UI refreshes databases it already finds in that directory on startup. The CLI updater remains the canonical way to do the initial population of a new local database directory.

## `refchecker-webui check` — single-paper checker (web-parity flags)

`refchecker-webui` has two subcommands. With no subcommand it serves the Web UI / API (the default behaviour above). The `check` subcommand runs the **same** pipeline the web app uses (`ProgressRefChecker`) against one paper from the terminal, reusing the real backend implementations rather than forking them. It exposes the web/API feature flags:

```bash
refchecker-webui check --paper 2406.01234
refchecker-webui check --paper ./paper.pdf --json
refchecker-webui check --paper ./refs.bib --check-retractions --suggest-missing
refchecker-webui check --paper 2406.01234 --check-hallucinations \
    --llm-provider anthropic --llm-model claude-sonnet-4-6
refchecker-webui check --paper ./paper.pdf --ai-detection api \
    --ai-detection-consent --ai-detection-key $PANGRAM_KEY
```

- `--check-hallucinations` — LLM deep hallucination check (needs a hallucination-capable provider/model/key).
- `--check-citation-order` — audit inline-citation numbering/ordering (abstains when unclear).
- `--check-retractions` — look up retractions, withdrawals, expressions of concern, corrections and journal versions of cited preprints ([statuses](FEATURES.md#notices-about-cited-works)).
- `--suggest-missing` — gap-finder co-citation suggestions (OpenAlex-resolved real works only).
- Cross-source enrichment backfill is **on by default**; pass `--no-enrich` to opt out.
- `--ai-detection {local,llm-judge,api}` — opt-in, advisory-only AI-text detection; **requires** `--ai-detection-consent`.
- `--detectors key1,key2` — local detectors to run; accepts registry keys and `hf:<repo_id>[@revision]`. Manage them with `--list-detectors`, `--search-detectors QUERY`, `--add-detector hf:<repo_id> [--ai-index N]`, `--remove-detector KEY`.
- `--calibrate-detector KEY --human-text PATH` — measure a detector's 1% / 0.1% false-positive thresholds on known-human text. Uncalibrated detectors report at most "medium".
- `--ai-detection-service` — `pangram`, `gptzero`, `sapling` or `assetfeed`; append `:<model>` to choose a service model.
- `--chatbot-traces` — quote leftover chatbot text (citation codes, `utm_source=chatgpt.com` links, "As an AI language model, I …") with its page. Also runs with `--ai-detection`.
- `--provenance-metadata` — validate Content Credentials (C2PA) in the PDF and its JPEG pictures, and show the PDF's own metadata.
- `--openai-provenance` [`--openai-provenance-key KEY`] — **send the PDF's pictures, never its text,** to OpenAI and report its marks. The key defaults to `OPENAI_API_KEY`.
- `--watermark-profile NAME_OR_PATH` — test the text for a SynthID-Text watermark made with **your own keys**. None of these checks can read the text watermarks of Claude, ChatGPT or Gemini, and "none found" is not evidence of human authorship. `--list-watermark-providers` / `--save-watermark-profile FILE.json` / `--remove-watermark-profile NAME` need no paper.
- `--llm-provider` / `--llm-model` / `--llm-endpoint` / `--llm-api-key`, and the same four for `--hallucination-...`, choose the models. Keys are better given in the environment: other users of the computer can see command lines.
- The options for AI text and AI marks are the same in `academic-refchecker`, also for lists.
- `--check-claims` — compare the sentences that cite a reference with the cited work; see [CITATION_CHECK.md](CITATION_CHECK.md).
- `--export FILE` — write the report of the app's Export menu (`.html`, `.md`, `.pdf`, `.docx`, `.json` or `.bib`; repeatable). `--corrections` adds each corrected reference.
- `--cache DIR`, `--contact-email`, `--ncbi-api-key`, `--s2-rps`, `--s2-max-attempts`, `--extra-sources` — as in `academic-refchecker`.
- With `--add-detector`: `--ai-index N` or `--human-index N` names the output class, and `--no-download` only registers the model.
- `--paper` takes one arXiv id or URL, DOI, PMID, PMCID, PDF URL or local `.pdf`, `.tex`, `.bbl`, `.bib` or `.txt` file, or `-` for standard input. For a list use `academic-refchecker --paper-list`.
- `--json` — print one JSON document to **stdout** (progress goes to **stderr**) with `paper_title`, `paper_source`, `source_type`, `summary`, `references`, plus `citation_order` / `retractions` / `suggestions` / `ai_detection` / `watermark` when their flags are set. A failed run prints `{"error": ..., "exit_code": ...}`.
- Exit codes are those of `academic-refchecker`: 0 finished, 1 wrong options or a missing file, key or package, 3 no references could be read, 130 stopped with Ctrl-C (what was checked is printed).

The server itself (`refchecker-webui` or `refchecker-webui serve`) takes `--host`, `--port`, `--reload`, `--limit-max-requests N` (restart the worker after N requests) and the database options.

Interactive surfaces (native PDF viewers + in-PDF links, 3D library / similar-papers graphs, the shareable per-check video, author hover cards) are **web/desktop-only** and are not exposed on the command line. Run `refchecker-webui check --help` for the authoritative flag list. The top-level [README.md](../README.md#feature-matrix-web--desktop--cli--api) carries the full Web / Desktop / CLI / API feature matrix.

## API Surface

### REST Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/api/check` | Start a new check from upload or URL |
| GET | `/api/history` | List prior checks |
| GET | `/api/history/{id}` | Fetch one check result |
| POST | `/api/recheck/{id}` | Re-run a saved check |
| DELETE | `/api/history/{id}` | Delete a saved check |
| PUT | `/api/history/{id}` | Update stored metadata such as title |
| GET | `/api/llm-configs` | List saved LLM configurations |
| POST | `/api/llm-configs` | Create a saved LLM configuration |
| PUT | `/api/llm-configs/{config_id}` | Update a saved LLM configuration |
| DELETE | `/api/llm-configs/{config_id}` | Delete a saved LLM configuration |
| POST | `/api/llm-configs/{config_id}/set-default` | Set the default extraction LLM configuration |
| POST | `/api/llm-configs/validate` | Validate an LLM provider/model/key combination |
| POST | `/api/llm-configs/models` | List the models a provider currently serves (`source` is `live` or `fallback`; keys are never returned) |
| GET | `/api/watermark/providers` | The available checks for AI marks, what cannot be checked and why, and stored key-profile summaries (never the keys) |
| POST | `/api/watermark/profiles` | Store a SynthID-Text key profile (admin-only in multi-user mode) |
| DELETE | `/api/watermark/profiles/{name}` | Delete a stored key profile (admin-only in multi-user mode) |
| POST | `/api/research/runs` | Start a research export (multipart: `paper_list` file or `identifiers`, CLI options such as `not_found_min_sources`, `not_found_sources`, `retry_indeterminate`, `s2_rps` and `s2_max_attempts`, LLM fields) |
| GET | `/api/research/runs?kind=research\|benchmark` | List the current user's research runs and benchmarks |
| GET | `/api/research/runs/{run_id}` | One run: status, progress, summary, files, validation result. A run started with `progress_only` has no summary unless `show_findings=true` |
| POST | `/api/research/runs/{run_id}/resume` | Resume a stopped or finished research run (finished papers and the references checked in unfinished ones are kept; `retry_failed`, `retry_indeterminate`, `s2_rps`, `s2_max_attempts`) |
| POST | `/api/research/runs/{run_id}/cancel` | Stop a running research run or benchmark |
| DELETE | `/api/research/runs/{run_id}` | Delete a run and its files |
| GET | `/api/research/runs/{run_id}/files/{name}` | Download an export file (fixed names only, e.g. `references.csv`, `summary.json`) |
| POST | `/api/research/runs/{run_id}/validation-sample` | Make a blinded validation sheet + key (`{n, flagged_fraction, seed}`) |
| POST | `/api/research/runs/{run_id}/validation-score` | Score uploaded rater sheets against the run's key |
| POST | `/api/research/validation-score` | Score rater sheets against an uploaded key (nothing is kept) |
| POST | `/api/benchmark/runs` | Upload a labelled benchmark file; returns detected columns and label values |
| POST | `/api/benchmark/runs/{run_id}/start` | Run or resume a benchmark with column/label overrides |

### WebSocket

Connect to `WS /api/ws/{session_id}` for live progress.

Common message types:

- `started`
- `extracting`
- `progress`
- `reference_result`
- `summary_update`
- `completed`
- `error`

Research runs and benchmarks use their run id as the session id and send
`run_started`, `run_progress` (`{completed, total, references, references_known, rate_limited, eta_seconds, ...}`) and `run_finished`
(`{status, error}`).

## Hallucination Check Flow

After normal database verification, suspicious references are sent through the deep hallucination checker. The checker first applies deterministic filters so year-only and minor venue differences do not trigger unnecessary LLM work. Suspicious cases include unverified references, low author overlap, identifier conflicts, and URLs that resolve to another work.

The hallucination LLM must perform a web search and return a structured result with a verdict, explanation, link, found title, found authors, and found year. If it finds a dedicated page for the cited work and returns `UNLIKELY`, RefChecker re-runs its standard title, author, and year comparisons against that LLM-found metadata. This reverification can clear stale unverified errors or wrong database-match errors when the LLM found the citation's actual source. If the recheck still finds substantive mismatches, the reference remains an error. If no exact source is found, or the source conflicts with the cited title/authors/identifier, the reference can be marked as a likely hallucination.

The Web UI shows these results on the reference card, adds any LLM-found source as an `llm_verified` URL, and includes the hallucination provider/model in check history.

## Frontend Layout

```text
web-ui/
├── src/
│   ├── components/
│   ├── stores/
│   ├── utils/
│   └── App.jsx
├── e2e/
├── public/
├── start.js
└── package.json
```

## Troubleshooting

### Backend does not start

- verify the Python environment and dependencies are installed
- use `pip install academic-refchecker[webui]` or `pip install -e ".[llm,webui]"`

### Frontend does not start

- verify `node --version` is 22.12+ (22.x, 24.x, or 26+)
- reinstall dependencies with `rm -rf node_modules && npm install`

### PDF extraction is limited

- configure an extraction LLM provider for best results
- if running without an LLM, verify GROBID is reachable at `GROBID_URL`
- if you expect Docker auto-start, verify Docker is installed and usable by the current user

### Hallucination checks are missing

- configure a hallucination-capable provider in Settings: OpenAI, ChatGPT, Anthropic, Google, or Azure
- make sure the selected hallucination configuration has an API key in the current mode
- extraction can succeed through GROBID or vLLM without enabling deep hallucination verification
