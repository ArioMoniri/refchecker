#!/usr/bin/env python3
"""
CLI entry point for the RefChecker backend.

Two subcommands:

  * ``serve``  — start the Web UI / API server (the historical default behaviour
                 of ``refchecker-webui``; running with no subcommand still
                 starts the server so existing invocations keep working).
  * ``check``  — run the SAME reference-checking pipeline the web app uses
                 (``ProgressRefChecker``) against a single paper from the
                 terminal, with feature-parity flags for hallucination checking,
                 inline-citation numbering/ordering, retraction screening,
                 gap-finder / co-citation suggestions, cross-source enrichment
                 backfill, and opt-in AI-generated-text detection. Emits a human
                 report and, with ``--json``, a structured JSON document.

The ``check`` subcommand reuses the real backend implementations — it never
forks or re-implements the verification, hallucination, retraction, gap-finder,
inline-citation, enrichment, or AI-detection logic. It calls exactly the code
the web/API layer calls (``backend.refchecker_wrapper.ProgressRefChecker``,
``refchecker.notices.check_notices``,
``backend.inline_citation_checker.inline_citation_report``,
``backend.gap_finder.find_gaps``).
"""

import sys
import os
import json
import asyncio
import argparse
import contextlib
import errno
import logging
import socket
from pathlib import Path

from refchecker.utils.extraction_status import (
    EXIT_CODE_ERROR, EXIT_CODE_EXTRACTION_FAILED, EXIT_CODE_INTERRUPTED, EXIT_CODE_OK, EXTRACTION_FAILED_STATUS,
)
from refchecker.utils.cli_support import (
    CliParser, database_path_error, leave, output_path_error, positive_float, positive_int,
    print_error, provider_package_error, save_stdin_document, write_file_atomically,
)


# ----------------------------------------------------------------------------
# Update notice (shared with the academic-refchecker CLI)
# ----------------------------------------------------------------------------

def _print_update_notice():
    """One dim stderr line when a newer release exists.

    Delegates to ``refchecker.utils.update_check`` (TTY-only, cached, never in
    CI or with REFCHECKER_NO_UPDATE_CHECK=1, never raises)."""
    try:
        from refchecker.__version__ import __version__
        from refchecker.utils.update_check import maybe_print_cli_update_notice
        maybe_print_cli_update_notice(__version__)
    except Exception:  # noqa: BLE001 - cosmetic only
        pass


# ----------------------------------------------------------------------------
# Web UI server (historical behaviour)
# ----------------------------------------------------------------------------

def _add_version(parser):
    from refchecker.__version__ import __version__
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")


def _env_number(name, default):
    """An integer from the environment; a value that is not a number is reported and ignored."""
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        print(f"Note: ignoring {name}={value!r}, which is not a number.", file=sys.stderr)
        return default


def build_serve_parser(subparsers=None):
    """Build the ``serve`` argument parser (standalone or as a subparser)."""
    kwargs = dict(
        description="Start the RefChecker Web UI / API server",
    )
    if subparsers is None:
        parser = CliParser(prog="refchecker-webui", **kwargs)
        _add_version(parser)
    else:
        parser = subparsers.add_parser("serve", help="Start the Web UI / API server", **kwargs)
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Host to bind to (default: 0.0.0.0)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=_env_number("PORT", 8000),
        help="Port to listen on (default: PORT env var or 8000)",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Enable auto-reload for development",
    )
    parser.add_argument(
        "--limit-max-requests",
        type=int,
        default=_env_number("UVICORN_LIMIT_MAX_REQUESTS", 0),
        help="Recycle worker after this many requests (0 = no limit, default: UVICORN_LIMIT_MAX_REQUESTS env var or 0)",
    )
    parser.add_argument(
        "--database-dir",
        type=str,
        help="Directory containing local DB files (semantic_scholar.db, openalex.db, crossref.db, dblp.db, acl_anthology.db)",
    )
    parser.add_argument("--s2-db", type=str, help="Path to local Semantic Scholar DB file")
    parser.add_argument("--openalex-db", type=str, help="Path to local OpenAlex DB file")
    parser.add_argument("--crossref-db", type=str, help="Path to local CrossRef DB file")
    parser.add_argument("--dblp-db", type=str, help="Path to local DBLP DB file")
    parser.add_argument("--acl-db", type=str, help="Path to local ACL Anthology DB file")
    parser.set_defaults(_handler=run_serve)
    return parser


def _apply_db_env(args):
    """Export the local-database overrides as env vars (server path)."""
    if getattr(args, "database_dir", None):
        os.environ["REFCHECKER_DATABASE_DIRECTORY"] = args.database_dir
    if getattr(args, "s2_db", None):
        os.environ["REFCHECKER_DB_PATH"] = args.s2_db
    if getattr(args, "openalex_db", None):
        os.environ["REFCHECKER_OPENALEX_DB_PATH"] = args.openalex_db
    if getattr(args, "crossref_db", None):
        os.environ["REFCHECKER_CROSSREF_DB_PATH"] = args.crossref_db
    if getattr(args, "dblp_db", None):
        os.environ["REFCHECKER_DBLP_DB_PATH"] = args.dblp_db
    if getattr(args, "acl_db", None):
        os.environ["REFCHECKER_ACL_DB_PATH"] = args.acl_db


def _listen_error(host, port):
    """Why the server cannot listen on *host*:*port*, else None."""
    try:
        info = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)[0]
        with socket.socket(info[0], info[1]) as probe:
            if os.name != "nt":  # there the option would allow a port in use
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind(info[4])
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            return f"port {port} is already in use. Is RefChecker already running? Otherwise choose another one with --port"
        return f"cannot listen on {host}, port {port}: {exc.strerror or exc}"
    return None


def run_serve(args):
    """Start the uvicorn server (the historical ``refchecker-webui`` behaviour)."""
    problem = database_path_error(args)
    if problem:
        print_error(problem)
        return 1
    _apply_db_env(args)
    if not 0 < args.port < 65536:
        print_error(f"--port {args.port} is not a port number (1 to 65535)")
        return 1

    try:
        import uvicorn
    except ImportError:
        print_error("uvicorn is not installed. Install it with: pip install 'academic-refchecker[webui]'")
        return 1

    problem = _listen_error(args.host, args.port)
    if problem:
        print_error(problem)
        return 1

    # Check if static frontend is bundled
    static_dir = Path(__file__).parent / "static"
    has_frontend = static_dir.exists() and (static_dir / "index.html").exists()

    print(f"Starting RefChecker Web UI on http://{args.host}:{args.port}")
    if has_frontend:
        print(f"Open http://localhost:{args.port} in your browser")
    else:
        print("Note: Frontend not bundled. Start it separately: cd web-ui && npm run dev")
    print()
    _print_update_notice()

    uvicorn_kwargs = dict(
        host=args.host,
        port=args.port,
        reload=args.reload,
    )
    if args.limit_max_requests > 0:
        uvicorn_kwargs["limit_max_requests"] = args.limit_max_requests

    uvicorn.run("backend.main:app", **uvicorn_kwargs)
    return 0


# ----------------------------------------------------------------------------
# Single-paper check (feature parity with the web/API)
# ----------------------------------------------------------------------------

class ConsentRequiredError(Exception):
    """Raised when an opt-in feature is requested without its explicit consent."""


class CheckOptionError(Exception):
    """The options cannot be used together or lack something; nothing was checked."""


class DetectorSelectionError(Exception):
    """Raised when ``--detectors`` names an unknown or not-installed detector.

    Carries the resolved ``installed`` / ``available`` rosters so the handler
    can print a clear, honest message (what is installed vs. what exists) and
    never silently drop or fabricate a detector.
    """

    def __init__(self, message, installed=None, available=None):
        super().__init__(message)
        self.installed = list(installed or [])
        self.available = list(available or [])


CHECK_EPILOG = """\
examples:
  refchecker-webui check --paper 2406.01234
  refchecker-webui check --paper ./paper.pdf --json
  refchecker-webui check --paper ./refs.bib --check-retractions --suggest-missing
  refchecker-webui check --paper 2406.01234 --check-hallucinations \\
      --llm-provider anthropic --llm-model claude-sonnet-4-6
  refchecker-webui check --paper ./paper.pdf --ai-detection api \\
      --ai-detection-consent --ai-detection-key $PANGRAM_KEY
  refchecker-webui check --paper ./paper.pdf --ai-detection local \\
      --ai-detection-consent --detectors desklib,e5-small-lora
  refchecker-webui check --list-detectors
  refchecker-webui check --search-detectors "ai text detector"
  refchecker-webui check --add-detector hf:org/model --ai-index 1
  refchecker-webui check --paper ./paper.pdf --ai-detection local \\
      --ai-detection-consent --detectors hf:org/model
  refchecker-webui check --calibrate-detector tmr --human-text ./human_corpus/

structured output:
  --json prints a single JSON document to stdout with keys:
    paper_title, paper_source, source_type, summary, references,
    and (when the corresponding flag is set) citation_order, retractions,
    suggestions, ai_detection, citation_check. When the check could not run it
    holds error and exit_code. Everything else goes to stderr.

exit codes:
  0    finished (findings do not change the exit code)
  1    wrong options, missing file or key, or an output file that could not be written
  3    the paper could not be read, or no references were found in it
  130  stopped with Ctrl-C; the references checked so far are reported

web/desktop-only features (NOT available from the CLI):
  Native in-app PDF viewers + in-PDF citation hyperlinks, the seen-library /
  similar-papers 3D graphs, the shareable per-check "video", and the author
  hover/pin profile cards are interactive UI surfaces. They are exposed only in
  the web app and the desktop (Tauri) build, not on the command line.

honesty notes:
  * No fabrication — every author / paper / DOI / count shown comes from a real
    resolved source; checks ABSTAIN rather than emit a wrong badge.
  * Cross-source enrichment backfill is ON by default (mirrors the web/API);
    pass --no-enrich to opt out.
  * AI-generated-text detection is OPT-IN and ADVISORY ONLY (never proof of
    misconduct) — it requires --ai-detection plus an explicit
    --ai-detection-consent flag.
  * Multi-detector AI-text compare is honest: only INSTALLED detectors run, an
    uninstalled detector NEVER reports a number (it abstains), and there is no
    synthetic "ensemble truth" — each detector's verdict is shown on its own.
    Run --list-detectors to see what is installed vs. available (incl. real
    size / tier / license and the heavy Tier-2 detectors that are opt-in only).
  * A detector only reports the "high" band when it has a low-false-positive
    operating point: one documented on its model card, or one you measured
    with --calibrate-detector on known-human text. Every other detector is
    UNCALIBRATED and its band is capped at "medium".
  * --add-detector accepts any Hugging Face sequence-classification model as
    hf:<repo_id>[@revision]. Such models are not reviewed by RefChecker, are
    never loaded with remote code, and start out uncalibrated.
"""


def _extra_sources(value):
    """argparse type of --extra-sources: the names, checked by the shared core."""
    from refchecker.checkers.extra_sources import parse_extra_sources
    try:
        return parse_extra_sources(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def build_check_parser(subparsers=None):
    """Build the ``check`` argument parser (standalone or as a subparser)."""
    kwargs = dict(
        description=(
            "Verify a paper's references using the same pipeline as the web app, "
            "with optional hallucination, inline-citation, retraction, gap-finder, "
            "enrichment, and AI-text-detection checks."
        ),
        epilog=CHECK_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if subparsers is None:
        parser = CliParser(prog="refchecker-webui check", **kwargs)
    else:
        parser = subparsers.add_parser(
            "check",
            help="Verify a single paper's references (feature parity with the web app)",
            **kwargs,
        )

    # --- input -------------------------------------------------------------
    # NOTE: ``--paper`` is required for an actual check, but NOT for the
    # registry-only ``--list-detectors`` query (which needs no paper). We
    # therefore validate its presence in ``run_check`` rather than via
    # ``required=True`` so ``--list-detectors`` can run standalone.
    parser.add_argument(
        "--paper",
        required=False,
        default=None,
        help=(
            "Paper to check: an arXiv id or URL, a DOI, PMID or PMCID, the address of an "
            "article page or PDF, or a local file (.pdf, .tex, .bbl, .bib, or .txt with "
            "references). '-' reads the document from standard input. For several papers "
            "use academic-refchecker --paper-list."
        ),
    )

    # --- LLM extraction / verification config ------------------------------
    parser.add_argument(
        "--llm-provider", default="anthropic",
        choices=["anthropic", "openai", "chatgpt", "google", "azure", "vllm", "litellm"],
        help="LLM provider for reference extraction (default: anthropic; mirrors the web default)",
    )
    parser.add_argument("--llm-model", default=None,
                        help="LLM model id (overrides the provider default). Any id the provider "
                             "serves is accepted; see --list-models")
    parser.add_argument("--list-models", nargs="?", const="", default=None, metavar="PROVIDER",
                        choices=["", "openai", "chatgpt", "anthropic", "google", "gemini",
                                 "azure", "vllm", "litellm", "all"],
                        help="List the models the provider currently serves for your key (live "
                             "query, newest first) and exit. PROVIDER defaults to --llm-provider. "
                             "Honors --llm-api-key / --llm-endpoint / --json. Needs no --paper.")
    parser.add_argument("--llm-endpoint", default=None,
                        help="Custom endpoint for the LLM provider")
    parser.add_argument("--llm-api-key", default=None,
                        help="API key for the LLM provider (else read from the provider's env var)")
    parser.add_argument("--no-llm", action="store_true",
                        help="Disable the LLM extractor (regex/structural extraction only)")
    parser.add_argument("--semantic-scholar-api-key", default=None,
                        help="Semantic Scholar API key (optional; raises rate limits). "
                             "Also read from SEMANTIC_SCHOLAR_API_KEY.")
    parser.add_argument("--s2-rps", type=positive_float, default=None,
                        help="Semantic Scholar requests per second (default: 1 with a key)")
    parser.add_argument("--s2-max-attempts", type=positive_int, default=None,
                        help="Attempts per Semantic Scholar request before it is given up")
    parser.add_argument("--contact-email", type=str, default=None,
                        help="Contact address sent to OpenAlex, Crossref, NCBI and Unpaywall "
                             "(or set REFCHECKER_CONTACT_EMAIL). Nothing is sent without it")
    parser.add_argument("--ncbi-api-key", type=str, default=None,
                        help="NCBI key for PubMed and PubMed Central (or set NCBI_API_KEY)")

    # --- local databases ---------------------------------------------------
    parser.add_argument("--database-dir", type=str,
                        help="Directory containing local DB files (semantic_scholar.db, openalex.db, ...)")
    parser.add_argument("--s2-db", type=str, help="Path to local Semantic Scholar DB file")
    parser.add_argument("--openalex-db", type=str, help="Path to local OpenAlex DB file")
    parser.add_argument("--crossref-db", type=str, help="Path to local CrossRef DB file")
    parser.add_argument("--dblp-db", type=str, help="Path to local DBLP DB file")
    parser.add_argument("--acl-db", type=str, help="Path to local ACL Anthology DB file")
    parser.add_argument("--cache", type=str, metavar="DIR", default=None,
                        help="Cache PDFs / extracted bibliographies in DIR to speed up repeat runs")

    # --- hallucination check (R56) -----------------------------------------
    parser.add_argument("--check-hallucinations", action="store_true",
                        help="Run the LLM hallucination check on each reference "
                             "(needs a hallucination-capable provider/model/key)")
    parser.add_argument("--hallucination-provider", default=None,
                        choices=["openai", "chatgpt", "anthropic", "google", "azure", "litellm"],
                        help="Provider for the hallucination check (defaults to --llm-provider when capable)")
    parser.add_argument("--hallucination-model", default=None,
                        help="Model for the hallucination check (defaults to the provider's default)")
    parser.add_argument("--hallucination-endpoint", default=None,
                        help="Endpoint for the hallucination LLM provider")
    parser.add_argument("--hallucination-api-key", default=None,
                        help="API key for the hallucination provider (else read from its env var)")

    # --- inline-citation numbering / ordering (R56) ------------------------
    parser.add_argument("--check-citation-order", action="store_true",
                        help="Audit inline-citation numbering/ordering "
                             "(gaps / out-of-order / duplicates / undefined / uncited; abstains when unclear)")

    # --- retraction check (R56) --------------------------------------------
    parser.add_argument("--check-retractions", action="store_true",
                        help="Look up retractions, withdrawals, expressions of concern, corrections and journal versions "
                             "of cited preprints (Crossref with Retraction Watch, OpenAlex, arXiv)")

    # --- gap-finder / co-citation suggestions (R56) ------------------------
    parser.add_argument("--suggest-missing", action="store_true",
                        help="Suggest frequently co-cited works missing from the bibliography "
                             "(OpenAlex-resolved real works only)")

    # --- enrichment backfill (on by default; R56) --------------------------
    parser.add_argument("--extra-sources", type=_extra_sources, default=None, metavar="LIST",
                        help="Also ask these sources when the standard ones have no match: "
                             "europe_pmc, open_library (books). Off by default.")
    parser.add_argument("--no-enrich", action="store_true",
                        help="Opt out of cross-source enrichment backfill "
                             "(counts/abstract/tldr/funding). Enrichment is ON by default.")

    # --- watermark / provenance checks (opt-in, advisory) -------------------
    parser.add_argument("--chatbot-traces", action="store_true",
                        help="Search for leftover chatbot text (citation codes such as oaicite, "
                             "links with utm_source=chatgpt.com, 'As an AI language model, I ...') "
                             "and quote it with its page. Also runs with --ai-detection and with "
                             "any other watermark or provenance check.")
    parser.add_argument("--watermark-profile", default=None, metavar="NAME_OR_PATH",
                        help="Test the manuscript text for a SynthID-Text watermark made with "
                             "YOUR OWN keys: a stored profile name or a path to a profile JSON "
                             "(tokenizer, keys, ngram_len). Cannot check text from Gemini, "
                             "Claude, ChatGPT or other hosted models; 'not detected' is not "
                             "evidence of human authorship.")
    parser.add_argument("--provenance-metadata", action="store_true",
                        help="Report the PDF's producer/creator tool and XMP source type, and "
                             "validate the C2PA Content Credentials in the PDF and its JPEG "
                             "pictures, naming the signer. Context only: metadata is easily "
                             "removed.")
    parser.add_argument("--openai-provenance", action="store_true",
                        help="Send the PDF's PICTURES (never its text) to OpenAI, to look for "
                             "OpenAI's own marks. This flag is your agreement to send them. "
                             "Needs your OpenAI API key.")
    parser.add_argument("--openai-provenance-key", default=None, metavar="KEY",
                        help="OpenAI API key for --openai-provenance "
                             "(default: the OPENAI_API_KEY environment variable).")
    parser.add_argument("--list-watermark-providers", action="store_true",
                        help="List the watermark checks that can run, those that cannot and why, "
                             "and the stored key profiles, then exit. "
                             "Honors --json. Needs no --paper.")
    parser.add_argument("--save-watermark-profile", default=None, metavar="PATH",
                        help="Validate a profile JSON and store it under its name, then exit.")
    parser.add_argument("--remove-watermark-profile", default=None, metavar="NAME",
                        help="Delete a stored watermark profile, then exit.")

    # --- AI-generated-text detection (opt-in; R56) -------------------------
    parser.add_argument("--ai-detection", choices=["local", "llm-judge", "api"], default=None,
                        help="Opt in to a score for AI-looking text in the manuscript body: "
                             "local (an installed detector), llm-judge (the hallucination-check "
                             "model, uncalibrated) or api (an outside service). ADVISORY ONLY: "
                             "English text, and human writing can be flagged.")
    parser.add_argument("--ai-detection-consent", action="store_true",
                        help="Explicit consent to run AI-text detection (REQUIRED with --ai-detection)")
    parser.add_argument("--ai-detection-service", default="pangram",
                        help="External AI-detection service for --ai-detection api: "
                             "pangram, gptzero, sapling or assetfeed (default: pangram). "
                             "Append ':<model>' to pick a service model version, "
                             "e.g. pangram:<model-name>.")
    parser.add_argument("--ai-detection-key", default=None,
                        help="API key for the external AI-detection service")
    parser.add_argument("--detectors", default=None, metavar="key1,key2",
                        help="Comma-separated local AI-text detector keys to run + compare "
                             "side-by-side (e.g. desklib,e5-small-lora). Only INSTALLED "
                             "detectors run; an uninstalled detector abstains (never a "
                             "fabricated number). Use with --ai-detection local. See "
                             "--list-detectors for the roster.")
    parser.add_argument("--search-detectors", default=None, metavar="QUERY",
                        help="Search Hugging Face for text-classification models "
                             "matching QUERY and exit (candidates only — not an "
                             "endorsement). Honors --json. Needs no --paper.")
    parser.add_argument("--add-detector", default=None, metavar="hf:REPO[@REV]",
                        help="Validate a Hugging Face sequence-classification model, "
                             "add it to your detector registry and download it, then "
                             "exit. Also installs a built-in detector by key. Set "
                             "HF_TOKEN for gated models. Needs no --paper.")
    parser.add_argument("--ai-index", type=int, default=None, metavar="N",
                        help="With --add-detector: index of the output class that "
                             "means AI-generated (required when the model's labels "
                             "do not say).")
    parser.add_argument("--human-index", type=int, default=None, metavar="N",
                        help="With --add-detector: index of the 'human' class for a "
                             "multi-class model (score = 1 - P(human)).")
    parser.add_argument("--no-download", action="store_true",
                        help="With --add-detector: register only, do not download.")
    parser.add_argument("--remove-detector", default=None, metavar="KEY",
                        help="Delete a detector's downloaded weights (and, for an "
                             "hf: detector, its registry entry and calibration) and exit.")
    parser.add_argument("--calibrate-detector", default=None, metavar="KEY",
                        help="Score known-human text (--human-text) with an installed "
                             "detector and store its thresholds at 1%% and 0.1%% false-"
                             "positive rate, then exit. Needs no --paper.")
    parser.add_argument("--human-text", action="append", default=None, metavar="PATH",
                        help="With --calibrate-detector: a file or directory of text "
                             "you know to be human-written (.txt/.md, or .jsonl with a "
                             "'text' field). Repeatable. Use text from the same field "
                             "and era as the papers you will check.")
    parser.add_argument("--clear-calibration", default=None, metavar="KEY",
                        help="Discard a detector's stored calibration and exit.")
    parser.add_argument("--list-detectors", action="store_true",
                        help="List the AI-text detector registry (installed / size / tier / "
                             "license, honest about un-runnable heavy Tier-2 detectors) and "
                             "exit. Honors --json. Needs no --paper.")

    # --- citation check (shared options) -----------------------------------
    from refchecker.claims.runner import add_arguments as add_claim_arguments
    add_claim_arguments(parser)

    # --- output ------------------------------------------------------------
    parser.add_argument("--json", action="store_true",
                        help="Emit the full result as a single JSON document on stdout")
    parser.add_argument("--export", action="append", default=None, metavar="FILE",
                        help="Also write the report the web app exports. The extension selects the format: "
                             ".html, .md, .pdf, .docx or .json; .bib writes the reference list "
                             "with the corrections applied. Repeatable")
    parser.add_argument("--corrections", action="store_true",
                        help="With --export: show each corrected reference next to the cited one")
    parser.add_argument("--debug", action="store_true",
                        help="Verbose progress logging on stderr")
    parser.add_argument("--check-update", action="store_true",
                        help="Check for a newer RefChecker release, print its release notes, and exit")
    parser.add_argument("--crash-reports", action="store_true",
                        help="List the locally saved crash reports and exit (nothing is ever sent; "
                             "set REFCHECKER_NO_CRASH_REPORTS=1 to stop recording them)")

    parser.set_defaults(_handler=run_check)
    return parser


def _input_error(paper):
    """Why ``--paper`` cannot be checked, or None. Local files and identifiers are told apart by the shared core."""
    from refchecker.core import corpus
    from refchecker.core.refchecker import resolve_input_spec
    kind, value = corpus.detect_spec_type(paper)
    if kind in (corpus.SPEC_DIRECTORY, corpus.SPEC_GLOB):
        return f"{paper} is more than one paper; use academic-refchecker --paper {paper}"
    if kind in (corpus.SPEC_FILE, corpus.SPEC_UNKNOWN):
        try:
            resolve_input_spec(paper)
        except ValueError as exc:
            return str(exc)
    return None


def _infer_source_type(paper: str):
    """Map a CLI ``--paper`` value to the (source_type, paper_source) pair used
    by ``ProgressRefChecker.check_paper`` — exactly the contract the web/API
    layer uses ('url' for arXiv ids/URLs, 'file' for local paths)."""
    candidate = Path(os.path.expanduser(paper))
    if candidate.exists() and candidate.is_file():
        return "file", str(candidate)
    return "url", paper


def _split_detector_keys(raw):
    """Parse a ``--detectors key1,key2`` value into an ordered, de-duped list of
    lowercased keys (drops empties; preserves first-seen order)."""
    out = []
    seen = set()
    for tok in (raw or "").split(","):
        k = tok.strip().lower()
        if k.startswith("hf:"):
            try:
                from refchecker.ai_detection import hf_registry
                k = hf_registry.normalize_key(k)
            except Exception:  # noqa: BLE001 — reported as unknown below
                pass
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _resolve_selected_detectors(raw):
    """Validate the ``--detectors`` selection against the live registry.

    Returns the ordered list of selected keys to run. RAISES
    :class:`DetectorSelectionError` (with the installed-vs-available rosters)
    when a key is unknown or not currently installed — so the CLI never runs a
    detector that would have to fabricate a number, and the user gets a clear
    "installed vs available" message.

    Honesty contract: only INSTALLED, runnable (Tier-1) detectors are accepted;
    heavy Tier-2 detectors are not runnable in this build and are rejected with
    the same clear roster.
    """
    keys = _split_detector_keys(raw)
    if not keys:
        return []

    from refchecker.ai_detection import model_manager as mm

    available = list(mm.all_detectors().keys())
    installed = [k for k in available if mm.is_detector_installed(k)]

    unknown = [k for k in keys if mm.get_detector(k) is None]
    not_installed = [
        k for k in keys
        if k not in unknown and not mm.is_detector_installed(k)
    ]
    if unknown or not_installed:
        parts = []
        if unknown:
            parts.append("unknown detector(s): " + ", ".join(unknown))
        if not_installed:
            parts.append("not installed: " + ", ".join(not_installed))
        msg = (
            "Cannot run --detectors — " + "; ".join(parts) + ". "
            "Installed: " + (", ".join(installed) or "(none)") + ". "
            "Available: " + ", ".join(available) + ". "
            "Install one with --add-detector KEY (a registry key or "
            "hf:<repo_id>) or from Settings → AI Detection (heavy Tier-2 "
            "detectors are not runnable in this build)."
        )
        raise DetectorSelectionError(msg, installed=installed, available=available)
    return keys


def _detector_registry_listing():
    """Build the registry roster (sorted: default first, then by tier) as a list
    of JSON-able dicts with REAL size / tier / license / installed status and the
    honest 'installable' flag for heavy Tier-2 detectors."""
    from refchecker.ai_detection import model_manager as mm

    rows = []
    for key, entry in mm.all_detectors().items():
        installable = bool(entry.get("installable"))
        eff = mm.effective_threshold(key)
        rows.append({
            "legacy": bool(entry.get("legacy")),
            "custom": bool(entry.get("custom")),
            "revision": entry.get("revision"),
            "calibrated": bool(eff["calibrated"]),
            "threshold": eff["high"],
            "threshold_source": eff["source"],
            "threshold_fpr": eff["fpr"],
            "key": key,
            "label": entry.get("label", key),
            "repo": entry.get("repo"),
            "arch": entry.get("arch"),
            "tier": entry.get("tier"),
            "size_mb": entry.get("size_mb"),
            "license": entry.get("license"),
            "heavy": bool(entry.get("heavy")),
            "installable": installable,
            "installed": bool(mm.is_detector_installed(key)) if installable else False,
            "default": key == mm.DEFAULT_DETECTOR,
            "raid_note": entry.get("raid_note"),
        })
    rows.sort(key=lambda r: (not r["default"], r["tier"], r["key"]))
    return rows


def run_list_detectors(args):
    """Handler for ``check --list-detectors``: print the detector registry and
    exit. Honors ``--json``; needs no ``--paper``."""
    try:
        rows = _detector_registry_listing()
    except Exception as e:  # noqa: BLE001
        print(f"Error listing detectors: {e}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        json.dump({"detectors": rows}, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0

    print("AI-text detectors (install on demand — never bundled):")
    print()
    for r in rows:
        if not r["installable"]:
            state = "heavy / not runnable in this build (opt-in only)"
        elif r["installed"]:
            state = "INSTALLED"
        else:
            state = "available (not installed)"
        flags = []
        if r["default"]:
            flags.append("default")
        if r["heavy"]:
            flags.append("heavy")
        if r.get("legacy"):
            flags.append("legacy")
        if r.get("custom"):
            flags.append("user-added")
        suffix = f"  [{', '.join(flags)}]" if flags else ""
        size = r.get("size_mb")
        size_str = f"~{size} MB" if size else "size unknown"
        print(f"  {r['key']}{suffix}")
        print(f"      {r['label']} · tier {r['tier']} · {size_str} · {r['license']}")
        print(f"      {state}")
        if r["installable"]:
            if r.get("calibrated"):
                print(f"      high band at score >= {r['threshold']:.3f} "
                      f"({r.get('threshold_source')})")
            else:
                print("      UNCALIBRATED — no low-false-positive operating point; "
                      "band capped at medium")
        if r.get("raid_note"):
            print(f"      {r['raid_note']}")
        print()
    print("An uninstalled detector ABSTAINS — it never reports a fabricated number.")
    print("'legacy' detectors were trained on older generators and are kept for "
          "comparison only.")
    print("Calibrate one on known-human text:  --calibrate-detector KEY --human-text PATH")
    print("Run a subset with:  --ai-detection local --ai-detection-consent "
          "--detectors key1,key2")
    return 0


def run_search_detectors(args):
    """Handler for ``check --search-detectors QUERY``."""
    from refchecker.ai_detection import hf_registry
    try:
        rows = hf_registry.search(args.search_detectors, limit=20)
    except hf_registry.HFDetectorError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    if getattr(args, "json", False):
        json.dump({"query": args.search_detectors, "results": rows}, sys.stdout,
                  indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    if not rows:
        print("No text-classification models matched.")
        return 0
    print("Hugging Face text-classification models (candidates only — a match is "
          "not an endorsement, and many are not AI-text detectors):")
    print()
    for r in rows:
        bits = [f"{r.get('downloads') or 0} downloads"]
        if r.get("license"):
            bits.append(str(r["license"]))
        if r.get("gated"):
            bits.append("gated")
        if r.get("last_modified"):
            bits.append("updated " + str(r["last_modified"])[:10])
        print(f"  {r['key']}")
        print(f"      {' · '.join(bits)}")
    print()
    print("Add one with:  --add-detector hf:<repo_id> [--ai-index N]")
    return 0


def _wait_for_detector(mm, key, json_mode):
    """Block until detector ``key``'s background download finishes."""
    import time
    last = None
    while True:
        st = mm.detector_status(key)
        if st.get("state") != "downloading":
            return st
        log = st.get("log") or []
        line = log[-1] if log else None
        if line and line != last and not json_mode:
            sys.stderr.write(f"  {line}\n")
            last = line
        time.sleep(1.0)


def run_add_detector(args):
    """Handler for ``check --add-detector``: register (hf:) + install."""
    from refchecker.ai_detection import hf_registry, model_manager as mm
    spec = (args.add_detector or "").strip()
    json_mode = bool(getattr(args, "json", False))
    no_download = bool(getattr(args, "no_download", False))
    if spec.lower() in mm.DETECTOR_REGISTRY:
        key = spec.lower()
    else:
        try:
            registered = hf_registry.register_custom(
                spec, ai_index=args.ai_index, human_index=args.human_index)
        except hf_registry.HFDetectorError as e:
            if json_mode:
                json.dump({"error": e.code, "message": str(e)}, sys.stdout, indent=2)
                sys.stdout.write("\n")
            else:
                print(f"Error ({e.code}): {e}", file=sys.stderr)
            return 1
        key = str(registered["key"])
        if not json_mode:
            print(f"Registered {key} ({registered.get('arch')}, "
                  f"~{registered.get('size_mb')} MB, license: {registered.get('license')}).")
            print("  Not reviewed by RefChecker; uncalibrated (band capped at medium) "
                  "until you run --calibrate-detector.")
    status = mm.detector_status(key)
    if not no_download:
        if not json_mode:
            sys.stderr.write(f"Downloading {key} ...\n")
        started = mm.start_detector_download(key)
        if started.get("state") == "downloading":
            status = _wait_for_detector(mm, key, json_mode)
        else:
            status = {**mm.detector_status(key), **{k: v for k, v in started.items()
                                                    if k in ("error", "message")}}
    ok = bool(status.get("installed")) or no_download
    if json_mode:
        status = dict(status)
        status.pop("log", None)
        json.dump({"detector": status}, sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
    elif status.get("installed"):
        print(f"Installed {key}. Run it with: --ai-detection local "
              f"--ai-detection-consent --detectors {key}")
    elif not ok:
        msg = status.get("message") or status.get("error") or status.get("state")
        print(f"Error: {key} was not installed ({msg}).", file=sys.stderr)
        for line in (status.get("log") or [])[-5:]:
            print(f"  {line}", file=sys.stderr)
    return 0 if ok else 1


def run_remove_detector(args):
    """Handler for ``check --remove-detector KEY``."""
    from refchecker.ai_detection import model_manager as mm
    entry = mm.get_detector(args.remove_detector)
    if not entry:
        print(f"Error: unknown detector {args.remove_detector!r}.", file=sys.stderr)
        return 1
    key = str(entry["key"])
    res = mm.remove_custom_detector(key) if entry.get("custom") else mm.delete_detector(key)
    if getattr(args, "json", False):
        res = dict(res)
        res.pop("log", None)
        json.dump({"detector": res}, sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
    else:
        print(f"{key}: {res.get('message') or res.get('state')}")
    return 1 if res.get("state") in ("error", "downloading") else 0


def run_calibrate_detector(args):
    """Handler for ``check --calibrate-detector KEY --human-text PATH``."""
    from refchecker.ai_detection import calibration
    paths = getattr(args, "human_text", None) or []
    if not paths:
        print("Error: --calibrate-detector needs --human-text PATH (known-human "
              "text to measure the false-positive rate on).", file=sys.stderr)
        return 1
    json_mode = bool(getattr(args, "json", False))

    def _progress(done, total):
        if not json_mode and (done == total or done % 25 == 0):
            sys.stderr.write(f"  scored {done}/{total} text windows\n")

    try:
        rec = calibration.calibrate_detector(args.calibrate_detector, paths,
                                             progress=_progress)
    except calibration.CalibrationError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001 — engine load / scoring failure
        print(f"Error: calibration failed: {e}", file=sys.stderr)
        return 1
    if json_mode:
        json.dump({"calibration": rec}, sys.stdout, indent=2, default=str)
        sys.stdout.write("\n")
        return 0
    print(f"Calibrated {rec['detector']} on {rec['n_samples']} human {rec['unit']}s "
          f"({rec['documents_read']} documents read).")
    print(f"  Human scores: median {rec['human_score_median']:.3f}, "
          f"max {rec['human_score_max']:.3f}")
    print(f"  Threshold at 1% FPR:   {rec['threshold_fpr_1']:.4f}  "
          "(now used as this detector's 'high' cut)")
    t01 = rec.get("threshold_fpr_0_1")
    if t01 is None:
        print("  Threshold at 0.1% FPR: not estimable (needs >= 1000 samples)")
    else:
        print(f"  Threshold at 0.1% FPR: {t01:.4f}")
    print("  These hold only for text like the corpus you supplied; they say "
          "nothing about how much AI text the detector catches.")
    return 0


def run_clear_calibration(args):
    """Handler for ``check --clear-calibration KEY``."""
    from refchecker.ai_detection import calibration, model_manager as mm
    entry = mm.get_detector(args.clear_calibration)
    key = str(entry["key"]) if entry else str(args.clear_calibration).strip().lower()
    removed = calibration.clear_calibration(key)
    print(f"{key}: calibration removed." if removed else f"{key}: no stored calibration.")
    return 0


def _resolve_db_paths(args):
    """Resolve local DB overrides via the same resolver the standalone CLI uses."""
    try:
        from refchecker.core.refchecker import resolve_database_paths
    except Exception:
        return None
    try:
        return resolve_database_paths(
            explicit_paths={
                "s2": getattr(args, "s2_db", None),
                "openalex": getattr(args, "openalex_db", None),
                "crossref": getattr(args, "crossref_db", None),
                "dblp": getattr(args, "dblp_db", None),
                "acl": getattr(args, "acl_db", None),
            },
            database_directory=getattr(args, "database_dir", None),
        )
    except Exception:
        return None


def _build_checker(args):
    """Construct a ``ProgressRefChecker`` mirroring the web/API defaults.

    Reuses the exact wrapper the web app uses; no logic is forked here.
    """
    from backend.refchecker_wrapper import ProgressRefChecker

    db_paths = _resolve_db_paths(args)
    db_path = (db_paths or {}).get("s2") if db_paths else None

    # Progress goes to stderr so stdout stays JSON-clean. The finished
    # references are kept so Ctrl-C can still report them.
    args._finished = finished = {}
    show_steps = sys.stderr.isatty()

    async def progress_callback(event_type, data):
        data = data if isinstance(data, dict) else {}
        if event_type == "reference_result" and data.get("index"):
            finished[data["index"]] = data
        elif event_type == "references_extracted":
            args._expected = data.get("total_refs")
        message = data.get("message") or ""
        if args.debug:
            print(f"[{event_type}] {message}", file=sys.stderr, flush=True)
        elif event_type == "error":
            args._reported = message
        elif show_steps and event_type in ("extracting", "progress") and message:
            print(message, file=sys.stderr, flush=True)

    ai_enabled = args.ai_detection is not None
    detection_mode = "both" if ai_enabled else "references"

    # Multi-detector selection (R61). Validated against the live registry in
    # ``_analyze_paper`` BEFORE we get here, so by this point the list contains
    # only installed, runnable detector keys (or is empty → single-detector
    # default path). An empty list keeps the byte-for-byte default behaviour.
    selected_detectors = getattr(args, "_selected_detectors", None) or []

    extraction_api_key = args.llm_api_key
    hallucination_api_key = args.hallucination_api_key
    if not args.no_llm and args.llm_provider == "chatgpt" and not extraction_api_key:
        from refchecker.llm.chatgpt_auth import get_access_token, login_interactive
        try:
            extraction_api_key = get_access_token("local")
        except Exception:
            login_interactive("local")
            extraction_api_key = get_access_token("local")
    if (
        args.check_hallucinations
        and (args.hallucination_provider or args.llm_provider) == "chatgpt"
        and not hallucination_api_key
    ):
        from refchecker.llm.chatgpt_auth import get_access_token, login_interactive
        try:
            hallucination_api_key = get_access_token("local")
        except Exception:
            login_interactive("local")
            hallucination_api_key = get_access_token("local")

    checker = ProgressRefChecker(
        llm_provider=args.llm_provider,
        llm_model=args.llm_model,
        api_key=extraction_api_key,
        endpoint=args.llm_endpoint,
        use_llm=(not args.no_llm),
        progress_callback=progress_callback,
        semantic_scholar_api_key=(
            args.semantic_scholar_api_key or os.getenv("SEMANTIC_SCHOLAR_API_KEY")
        ),
        db_path=db_path,
        db_paths=db_paths,
        cache_dir=args.cache,
        # Hallucination check: only wire a provider when the user asked for it.
        hallucination_provider=(
            args.hallucination_provider if args.check_hallucinations else None
        ),
        hallucination_model=(args.hallucination_model if args.check_hallucinations else None),
        hallucination_api_key=(hallucination_api_key if args.check_hallucinations else None),
        hallucination_endpoint=(args.hallucination_endpoint if args.check_hallucinations else None),
        ai_detection_enabled=ai_enabled,
        ai_detection_backend=(args.ai_detection or "local"),
        ai_detection_api_key=args.ai_detection_key,
        ai_detection_consent=bool(args.ai_detection_consent),
        ai_detection_service=args.ai_detection_service,
        ai_detection_detectors=selected_detectors,
        watermark_profile=getattr(args, "watermark_profile", None),
        provenance_metadata=bool(getattr(args, "provenance_metadata", False)),
        chatbot_traces=bool(getattr(args, "chatbot_traces", False)),
        openai_provenance=bool(getattr(args, "openai_provenance", False)),
        openai_provenance_api_key=(
            (getattr(args, "openai_provenance_key", None) or os.environ.get("OPENAI_API_KEY"))
            if getattr(args, "openai_provenance", False) else None),
        detection_mode=detection_mode,
        enrich_enabled=(not args.no_enrich),
        extra_sources=args.extra_sources,
    )
    if not args.no_llm and getattr(checker, "llm", True) is None:
        print(f"Note: no usable {args.llm_provider} API key, so the references are read without a language model. "
              "Set the provider's key (or --llm-api-key), or pass --no-llm to hide this note.", file=sys.stderr)
    if args.check_hallucinations and not getattr(checker.hallucination_verifier, "available", False):
        raise CheckOptionError("--check-hallucinations needs an API key for "
                               f"{args.hallucination_provider or args.llm_provider} "
                               "(--hallucination-api-key, --llm-api-key or its environment variable)")
    return checker


def _references_of(result):
    return result.get("references") or []


def _paper_title(result, source_type, paper_source, args):
    title = result.get("paper_title")
    if source_type == "file" and title in (None, "", "Unknown Paper"):
        return "Standard input" if getattr(args, "_from_stdin", False) else Path(paper_source).name
    return title


async def _analyze_paper(args):
    """Run the full check + requested extra analyses, returning a JSON-able dict.

    Each extra analysis calls the SAME backend function the web/API endpoints
    call, on the references / paper text produced by this run.
    """
    if args.ai_detection is not None and not args.ai_detection_consent:
        raise ConsentRequiredError(
            "--ai-detection requires the explicit --ai-detection-consent flag "
            "(AI-text detection is opt-in and advisory only)."
        )

    # Resolve + validate the multi-detector selection against the live registry
    # (raises DetectorSelectionError listing installed vs available on a miss).
    # ``--detectors`` only applies to the local backend; warn but don't fail if
    # paired with a different backend so the run still proceeds honestly.
    selected = _resolve_selected_detectors(getattr(args, "detectors", None))
    if selected and args.ai_detection != "local":
        sys.stderr.write(
            "Note: --detectors only applies to --ai-detection local; "
            "ignoring the multi-detector selection for this run.\n"
        )
        selected = []
    args._selected_detectors = selected

    source_type, paper_source = _infer_source_type(args.paper)

    checker = _build_checker(args)
    try:
        result = await checker.check_paper(paper_source, source_type)
    finally:
        # Release the dedicated hallucination executor if present.
        close = getattr(checker, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass

    refs = _references_of(result)

    output = {
        "paper_title": _paper_title(result, source_type, paper_source, args),
        "paper_source": result.get("paper_source") or paper_source,
        "source_type": source_type,
        "extraction_method": result.get("extraction_method"),
        "extraction_problems": result.get("extraction_problems") or [],
        "summary": result.get("summary", {}),
        "references": refs,
    }
    for key in ("extraction_status", "extraction_failure_reason"):
        if result.get(key):
            output[key] = result[key]
    if "ai_detection" in result:
        output["ai_detection"] = result.get("ai_detection")
    if "watermark" in result:
        output["watermark"] = result.get("watermark")

    # --- inline-citation numbering/ordering --------------------------------
    if args.check_citation_order:
        from backend.inline_citation_checker import inline_citation_report
        paper_text = ""
        if source_type == "file" and os.path.exists(paper_source):
            try:
                if paper_source.lower().endswith(".pdf"):
                    from backend.refchecker_wrapper import _extract_pdf_text_cli_style
                    paper_text = _extract_pdf_text_cli_style(paper_source, None)
                else:
                    from refchecker.utils.text_files import read_text_file
                    paper_text = read_text_file(paper_source)
            except Exception:
                paper_text = ""
        output["citation_order"] = inline_citation_report(paper_text or "", refs)

    # --- retraction screening ----------------------------------------------
    if args.check_retractions:
        from refchecker import notices
        output["retractions"] = notices.check_notices(refs)
        notices.attach_notices(refs, output["retractions"])

    # --- gap-finder / co-citation suggestions ------------------------------
    if args.suggest_missing:
        from backend.gap_finder import find_gaps
        output["suggestions"] = find_gaps(refs)

    return output


def _claim_check_job(args):
    """The citation check for these options, or None. Raises ClaimCheckError."""
    from refchecker.claims.runner import job_from_args
    return job_from_args(
        args, provider=args.llm_provider, model=args.llm_model, api_key=args.llm_api_key,
        endpoint=args.llm_endpoint, cache_dir=args.cache,
        printer=(lambda line: sys.stderr.write(line + "\n")) if args.json else print,
    )


def _run_claim_check(job, args, output):
    """Add the citation check to *output*. A problem is reported there and never discards the reference results.

    Called outside the event loop, so Ctrl+C stops the run and keeps what is finished.
    """
    from refchecker.claims.export import audit
    from refchecker.claims.runner import document_for_source
    paper = {"title": output.get("paper_title"), "input": output.get("paper_source")}
    try:
        document = document_for_source(output["paper_source"], output["source_type"], args.cache)
        output["citation_check"] = audit(job.check(document, _references_of(output), paper), paper=paper)
    except (ValueError, OSError) as e:
        output["citation_check"] = {"error": str(e)}
        print(f"Citation check: {e}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - the reference results must not be lost with it
        message = f"It stopped because of an unexpected error ({type(e).__name__})."
        output["citation_check"] = {"error": message}
        print(f"Citation check: {message}", file=sys.stderr)
    finally:
        job.close()


_STATUS_LINES = (
    ("hallucination", "Likely hallucinated"), ("error", "Errors"), ("warning", "Warnings"), ("unverified", "Unverified"),
)


def _print_flagged_references(output):
    """What to look at, most serious first, each reference once under its status."""
    from backend.reference_status import effective_reference_status
    by_status = {}
    for ref in output.get("references") or []:
        by_status.setdefault(effective_reference_status(ref), []).append(ref)
    for status, heading in _STATUS_LINES:
        refs = by_status.get(status) or []
        if not refs:
            continue
        print(f"\n{heading}")
        for ref in refs:
            print(f"  [{ref.get('index')}] {ref.get('title') or ref.get('cited_url') or 'Untitled reference'}")
            findings = [*(ref.get("errors") or []), *(ref.get("warnings") or [])]
            if status == "hallucination":
                findings.insert(0, {"error_details": (ref.get("hallucination_assessment") or {}).get("explanation")})
            for finding in findings:
                detail = finding.get("error_details") or finding.get("warning_details") or ""
                for number, line in enumerate(str(detail).strip().splitlines()):
                    print(f"      {'- ' if number == 0 else '  '}{line.strip()}")


def _print_human_report(output):
    """Print a concise human-readable report to stdout."""
    s = output.get("summary", {}) or {}
    if output.get("interrupted"):
        print("INTERRUPTED: this report covers only the references checked so far.\n")
    title = output.get("paper_title") or "(unknown title)"
    print(f"Paper: {title}")
    print(f"Source: {output.get('paper_source')} [{output.get('source_type')}]")
    print()
    print("Summary")
    print(f"  References:   {s.get('total_refs', len(output.get('references', [])))}")
    print(f"  Verified:     {s.get('verified_count', 0)}")
    print(f"  Errors:       {s.get('errors_count', 0)}")
    print(f"  Warnings:     {s.get('warnings_count', 0)}")
    print(f"  Suggestions:  {s.get('suggestions_count', 0)}")
    print(f"  Unverified:   {s.get('unverified_count', 0)}")
    if s.get("hallucination_count") is not None:
        print(f"  Hallucinations: {s.get('hallucination_count', 0)}")
    for number, ref in enumerate(output.get("references") or [], 1):
        if ref.get("repeats_reference"):
            print(f"  Reference {number} lists the same work as reference {ref['repeats_reference']}: {ref.get('title') or ''}")
    _print_flagged_references(output)

    co = output.get("citation_order")
    if co is not None:
        badge = (co.get("badge") or {}).get("label") or co.get("scheme") or "n/a"
        status = "ABSTAINED" if co.get("abstained") else "checked"
        print()
        print(f"Inline-citation order: {status} (scheme={co.get('scheme')}, {badge})")
        for issue in (co.get("issues") or [])[:20]:
            print(f"  - [{issue.get('severity')}] {issue.get('type')}: {issue.get('detail')}")

    rt = output.get("retractions")
    if rt is not None:
        print()
        from refchecker.notices import summary_lines as notice_lines
        for line in notice_lines(rt):
            print(line)

    sg = output.get("suggestions")
    if sg is not None:
        print()
        sugg = sg.get("suggestions") or []
        print(f"Suggested missing works (co-citation): {len(sugg)} "
              f"(analyzed {sg.get('analyzed', 0)} of {sg.get('checked', 0)} DOIs, "
              f"source={sg.get('source')})")
        for c in sugg[:20]:
            print(f"  - x{c.get('co_citations')}  {c.get('title')}  {c.get('openalex_url')}")
        if sg.get("note"):
            print(f"  note: {sg['note']}")

    wm = output.get("watermark")
    if isinstance(wm, dict):
        from refchecker.watermark import summary_lines
        print()
        print("AI marks and chatbot traces (advisory)")
        for line in summary_lines(wm):
            print(f"  {line}")

    ai = output.get("ai_detection")
    if ai is not None and isinstance(ai, dict):
        print()
        band = ai.get("band") or ai.get("label") or "n/a"
        score = ai.get("overall_score", ai.get("score"))
        print(f"AI-text detection (advisory): band={band} score={score} "
              f"backend={ai.get('backend_used') or ai.get('backend')}")
        if ai.get("summary"):
            print(f"  {ai['summary']}")
        from refchecker.ai_detection.base import abstain_note
        if abstain_note(ai):
            print(f"  {abstain_note(ai)}")
        if ai.get("calibrated") is False and str(ai.get("backend_used") or "").startswith("local"):
            capped = " — band capped at medium" if ai.get("band_capped") else ""
            print(f"  UNCALIBRATED detector ({ai.get('detector_key') or 'local'}): "
                  f"no low-false-positive operating point{capped}.")
        elif ai.get("calibrated") and ai.get("threshold_source"):
            print(f"  high band at score >= {ai.get('high_threshold')} "
                  f"({ai.get('threshold_source')})")
        # Multi-detector compare (R61): show each detector's OWN verdict — no
        # synthetic ensemble; an uninstalled detector shows no score.
        multi = ai.get("multi")
        if isinstance(multi, dict) and multi.get("detectors"):
            print("  Detectors compared (each verdict shown honestly):")
            for d in multi.get("detectors") or []:
                dscore_raw = d.get("overall_score", d.get("score"))
                dscore = dscore_raw if dscore_raw is not None else "—"
                dband = d.get("band") or "n/a"
                cal = "" if d.get("calibrated") or dscore_raw is None \
                    else " [uncalibrated, capped at medium]"
                print(f"    - {d.get('key')}: band={dband} score={dscore}{cal}")
            comp = multi.get("comparison") or {}
            if comp.get("band_agreement") is not None:
                agree = "agree" if comp.get("band_agreement") else "DISAGREE"
                print(f"    (document-band: {agree})")


def run_watermark_admin(args):
    """Paper-less watermark commands: list providers, save or remove a profile."""
    from refchecker import watermark
    from refchecker.watermark import profiles, providers

    if getattr(args, "save_watermark_profile", None):
        try:
            with open(os.path.expanduser(args.save_watermark_profile), "r", encoding="utf-8") as fh:
                view = profiles.save_profile(json.load(fh))
        except (OSError, ValueError) as e:  # ProfileError is a ValueError
            print(f"Error: {e}", file=sys.stderr)
            return 1
        print(f"Stored watermark profile '{view['name']}' "
              f"({view['depth']} keys, fingerprint {view['fingerprint']}).")
        return 0

    if getattr(args, "remove_watermark_profile", None):
        try:
            removed = profiles.delete_profile(args.remove_watermark_profile)
        except profiles.ProfileError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1
        if not removed:
            print(f"Error: no stored watermark profile named "
                  f"'{args.remove_watermark_profile}'.", file=sys.stderr)
            return 1
        print(f"Removed watermark profile '{args.remove_watermark_profile}'.")
        return 0

    payload = {"providers": providers.list_providers(),
               "cannot_check": providers.list_cannot_check(),
               "profiles": profiles.list_profiles(),
               "disclaimer": watermark.DISCLAIMER}
    if getattr(args, "json", False):
        json.dump(payload, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0
    print("Watermark checks that can run")
    for p in payload["providers"]:
        print(f"  {p['key']:<16} {p['label']}")
        print(f"      {p['description']}")
    print()
    print("Cannot be checked, and why")
    for row in payload["cannot_check"]:
        print(f"  {row['label']}")
        print(f"      {row['reason']}")
        print(f"      {row['link_label']}: {row['link']}")
    print()
    if payload["profiles"]:
        print("Stored key profiles (use with --watermark-profile NAME)")
        for v in payload["profiles"]:
            print(f"  {v['name']}: tokenizer={v['tokenizer']} keys={v['depth']} "
                  f"ngram_len={v['ngram_len']} fingerprint={v['fingerprint']}")
    else:
        print("No stored key profiles. Add one with --save-watermark-profile PATH, "
              "or pass a profile file to --watermark-profile.")
    print()
    print(payload["disclaimer"])
    return 0


def run_check(args):
    """Handler for the ``check`` subcommand."""
    if (getattr(args, "list_watermark_providers", False)
            or getattr(args, "save_watermark_profile", None)
            or getattr(args, "remove_watermark_profile", None)):
        return run_watermark_admin(args)

    if getattr(args, "check_update", False):
        from refchecker.__version__ import __version__
        from refchecker.utils.update_check import run_check_update_command
        return run_check_update_command(__version__)

    if getattr(args, "crash_reports", False):
        from refchecker.utils.crash_report import run_list_command
        return run_list_command()

    # Registry-only query: no paper, no pipeline. Honors --json.
    if getattr(args, "list_detectors", False):
        return run_list_detectors(args)
    if getattr(args, "search_detectors", None):
        return run_search_detectors(args)
    if getattr(args, "add_detector", None):
        return run_add_detector(args)
    if getattr(args, "remove_detector", None):
        return run_remove_detector(args)
    if getattr(args, "calibrate_detector", None):
        return run_calibrate_detector(args)
    if getattr(args, "clear_calibration", None):
        return run_clear_calibration(args)

    # Live model list from the shared core (same function the web app calls).
    if getattr(args, "list_models", None) is not None:
        from refchecker.llm.model_catalog import print_model_lists
        return print_model_lists(
            args.list_models,
            default_provider=args.llm_provider,
            api_key=args.llm_api_key,
            endpoint=args.llm_endpoint,
            as_json=bool(getattr(args, "json", False)),
        )

    problem = _prepare_check(args)
    if problem:
        return _failed(args, problem, EXIT_CODE_ERROR)
    _print_update_notice()

    from refchecker.claims.runner import ClaimCheckError
    exit_code = EXIT_CODE_OK
    try:
        # Anything a library prints belongs on stderr: stdout holds the result only.
        with contextlib.redirect_stdout(sys.stderr):
            claim_check = _claim_check_job(args)
            try:
                output = asyncio.run(_analyze_paper(args))
                if claim_check is not None and _references_of(output):
                    _run_claim_check(claim_check, args, output)
            except KeyboardInterrupt:
                output = _partial_output(args)
                exit_code = EXIT_CODE_INTERRUPTED
        if output is None:
            return _failed(args, "interrupted before any reference was checked", EXIT_CODE_INTERRUPTED)
        if output.get("extraction_status") == EXTRACTION_FAILED_STATUS:
            exit_code = EXIT_CODE_EXTRACTION_FAILED
        exports = [(path, _render_export(args, output, path)) for path in args.export or []]
    except (ConsentRequiredError, CheckOptionError, DetectorSelectionError, ClaimCheckError) as e:
        return _failed(args, e, EXIT_CODE_ERROR)
    except (ValueError, OSError) as e:
        # The paper itself could not be fetched or read: the same exit code as academic-refchecker.
        return _failed(args, getattr(args, "_reported", None) or e, EXIT_CODE_EXTRACTION_FAILED)
    except ModuleNotFoundError as e:
        return _failed(args, f"the {e.name} package is not installed. "
                             "Install it with: pip install 'academic-refchecker[webui]'", EXIT_CODE_ERROR)
    except Exception as e:  # noqa: BLE001
        # Same shared crash report + one-line notice as academic-refchecker.
        from refchecker.utils.crash_report import print_crash_notice, record_crash
        print_crash_notice(record_crash(e, source="cli"))
        return _failed(args, f"the check stopped: {e}", EXIT_CODE_ERROR)

    if args.json:
        json.dump(output, sys.stdout, indent=2, default=str, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        _print_human_report(output)
    if exit_code == EXIT_CODE_EXTRACTION_FAILED:
        print_error(output.get("extraction_failure_reason") or "no references could be read from the paper")
    for path, content in exports:
        try:
            write_file_atomically(path, lambda handle, data=content: handle.write(data),
                                  binary=isinstance(content, bytes))
        except OSError as e:
            print_error(f"could not write {path}: {e.strerror or e}")
            return EXIT_CODE_ERROR
        print(f"Written: {path}", file=sys.stderr)
    if exit_code == EXIT_CODE_INTERRUPTED:
        print("Interrupted.", file=sys.stderr)
    return exit_code


_EXPORT_FORMATS = {".html": "html", ".htm": "html", ".md": "md", ".pdf": "pdf", ".docx": "docx",
                   ".json": "json", ".bib": "bibtex"}


def _prepare_check(args):
    """Validate the options and set up logging. Returns an error message, or None."""
    from refchecker.core.refchecker import setup_logging
    setup_logging(console_level=logging.INFO if args.debug else logging.ERROR)
    if not args.debug:
        # The check reports its own failure once, in plain words.
        logging.getLogger("backend.refchecker_wrapper").setLevel(logging.CRITICAL)
    if not args.paper:
        return "nothing to check: give --paper (refchecker-webui check --help shows examples)"
    if args.no_llm and (args.hallucination_provider or args.check_hallucinations):
        if not args.hallucination_provider:
            return "--check-hallucinations with --no-llm needs --hallucination-provider"
    if args.corrections and not args.export:
        return "--corrections has no effect without --export"
    problem = (None if args.no_llm else provider_package_error(args.llm_provider)) \
        or provider_package_error(args.hallucination_provider) or database_path_error(args)
    if problem:
        return problem
    for path in args.export or []:
        if os.path.splitext(path)[1].lower() not in _EXPORT_FORMATS:
            return f"--export {path}: the name must end in {', '.join(_EXPORT_FORMATS)}"
        problem = output_path_error(path)
        if problem:
            return problem
    if args.paper == "-":
        try:
            args.paper = save_stdin_document()
        except (OSError, ValueError) as e:
            return str(e)
        args._from_stdin = True
    for option, variable in (("contact_email", "REFCHECKER_CONTACT_EMAIL"), ("ncbi_api_key", "NCBI_API_KEY"),
                             ("s2_rps", "REFCHECKER_S2_RPS"), ("s2_max_attempts", "REFCHECKER_S2_MAX_ATTEMPTS")):
        if getattr(args, option):
            os.environ[variable] = str(getattr(args, option))
    return _input_error(args.paper)


def _failed(args, message, exit_code):
    """Report a run without a result on stderr and, with --json, as the JSON document."""
    print_error(message)
    if args.json:
        json.dump({"error": str(message), "exit_code": exit_code}, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    return exit_code


def _partial_output(args):
    """The result of an interrupted check: the references that were finished, or None."""
    from backend.reference_status import effective_reference_status
    finished = getattr(args, "_finished", None) or {}
    references = [finished[index] for index in sorted(finished)
                  if effective_reference_status(finished[index]) not in ("pending", "checking", "unchecked")]
    if not references:
        return None
    statuses = [effective_reference_status(ref) for ref in references]
    source_type, paper_source = _infer_source_type(args.paper)
    return {
        "paper_title": _paper_title({}, source_type, paper_source, args),
        "paper_source": paper_source,
        "source_type": source_type,
        "interrupted": True,
        "summary": {
            "total_refs": getattr(args, "_expected", None) or len(references),
            "processed_refs": len(references),
            "errors_count": sum(len(ref.get("errors") or []) for ref in references),
            "warnings_count": sum(len(ref.get("warnings") or []) for ref in references),
            "suggestions_count": sum(len(ref.get("suggestions") or []) for ref in references),
            "unverified_count": statuses.count("unverified"),
            "hallucination_count": statuses.count("hallucination"),
            "verified_count": statuses.count("verified") + statuses.count("suggestion"),
        },
        "references": references,
    }


def _render_export(args, output, path):
    """The content of one ``--export`` file, from the web app's own export code."""
    from backend import export
    form = _EXPORT_FORMATS[os.path.splitext(path)[1].lower()]
    if form == "json":
        return json.dumps(output, indent=2, default=str, ensure_ascii=False) + "\n"
    if form == "bibtex":
        rows = export.serialize_reference_list(_references_of(output), form)
        return "\n\n".join(row["formatted"] for row in rows) + "\n"
    try:
        return export.render_export(output, form, corrections=args.corrections)[0]
    except export.PdfEngineUnavailableError as e:
        raise CheckOptionError(str(e)) from e


# ----------------------------------------------------------------------------
# Top-level dispatch
# ----------------------------------------------------------------------------

def build_parser():
    parser = CliParser(
        prog="refchecker-webui",
        description="RefChecker backend: serve the Web UI/API, or check a paper from the CLI.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_version(parser)
    subparsers = parser.add_subparsers(dest="command")
    build_serve_parser(subparsers)
    build_check_parser(subparsers)
    return parser


def parse_args(argv=None):
    """Parse argv.

    A known subcommand (``serve``/``check``) — or any ``-h``/``--help`` request —
    goes through the full subcommand parser. Otherwise the invocation is treated
    as the legacy server form (so historical ``refchecker-webui --port 9000``
    keeps working without an explicit ``serve``)."""
    if argv is None:
        argv = sys.argv[1:]
    known_subcommands = {"serve", "check"}
    first_positional = next((a for a in argv if not a.startswith("-")), None)
    wants_help = "-h" in argv or "--help" in argv or "--version" in argv

    if argv and argv[0] == "check":
        # On its own, so an unknown option points to the help of ``check``.
        args = build_check_parser().parse_args(argv[1:])
        args.command = "check"
        return args
    if first_positional in known_subcommands or wants_help:
        parser = build_parser()
        args = parser.parse_args(argv)
        if getattr(args, "command", None) is None:
            # bare top-level `--help` already printed and exited; reaching here
            # means no subcommand on a help-less run → fall through to serve.
            args.command = "serve"
            args._handler = run_serve
        return args

    # Legacy server form: no subcommand token, no help → start the server.
    parser = build_serve_parser()
    args = parser.parse_args(argv)
    args.command = "serve"
    return args


def main():
    # Load .env file if present (so OAuth secrets / API keys are available)
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    except ImportError:
        pass

    args = parse_args()
    # Local crash reports (refchecker.utils.crash_report); never sent anywhere.
    try:
        from refchecker.utils.crash_report import install_crash_handlers
        install_crash_handlers("cli" if getattr(args, "command", None) == "check" else "backend")
    except Exception:  # noqa: BLE001
        pass
    handler = getattr(args, "_handler", run_serve)
    return handler(args) or 0


def run():
    """Entry point of the ``refchecker-webui`` command."""
    leave(main())


if __name__ == "__main__":
    run()
