"""Command line of the AI-text and AI-mark checks: options, their rules, and the commands that need no paper.

Used by ``academic-refchecker`` and ``refchecker-webui check``. The checks
themselves run in :mod:`refchecker.core.ai_checks`.
"""

import argparse
import json
import os
import sys
from typing import Any, Optional

from refchecker.utils.cli_support import print_error


class ConsentRequiredError(ValueError):
    """Raised when an opt-in feature is requested without its explicit consent."""


class DetectorSelectionError(ValueError):
    """Raised when ``--detectors`` names an unknown or not-installed detector.

    Carries the resolved ``installed`` / ``available`` rosters so the handler
    can print a clear, honest message (what is installed vs. what exists) and
    never silently drop or fabricate a detector.
    """

    def __init__(self, message, installed=None, available=None):
        super().__init__(message)
        self.installed = list(installed or [])
        self.available = list(available or [])


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser = parser.add_argument_group(
        "AI text and AI marks", "Opt-in and advisory: never proof of who wrote a text. See docs/FEATURES.md.")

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


def openai_key(args: Any) -> Optional[str]:
    """The key for --openai-provenance; an unrelated key is not picked up without that option."""
    if not getattr(args, "openai_provenance", False):
        return None
    return getattr(args, "openai_provenance_key", None) or os.environ.get("OPENAI_API_KEY")


def prepare(args: Any) -> None:
    """Check the options before any work is done and set ``args._selected_detectors``.

    Raises :class:`ConsentRequiredError`, :class:`DetectorSelectionError` or
    another ``ValueError`` with a message for the user.
    """
    if args.ai_detection is not None and not args.ai_detection_consent:
        raise ConsentRequiredError(
            "--ai-detection requires the explicit --ai-detection-consent flag "
            "(AI-text detection is opt-in and advisory only)."
        )
    if args.ai_detection == "llm-judge" and args.no_llm and not args.hallucination_provider:
        raise ValueError("--ai-detection llm-judge asks a language model and cannot be combined with --no-llm")
    if args.openai_provenance_key and not args.openai_provenance:
        raise ValueError("--openai-provenance-key has no effect without --openai-provenance")
    if args.watermark_profile:
        from refchecker.watermark.profiles import load_profile
        load_profile(args.watermark_profile)

    # Raises DetectorSelectionError listing installed vs available on a miss.
    selected = resolve_selected_detectors(args.detectors)
    if selected and args.ai_detection != "local":
        sys.stderr.write(
            "Note: --detectors only applies to --ai-detection local; "
            "ignoring the multi-detector selection for this run.\n"
        )
        selected = []
    args._selected_detectors = selected


def run_command(args: Any) -> Optional[int]:
    """Run a command that needs no paper. Returns its exit code, or None when none was asked for."""
    if args.list_watermark_providers or args.save_watermark_profile or args.remove_watermark_profile:
        return run_watermark_admin(args)
    for name, handler in (
            ("list_detectors", run_list_detectors), ("search_detectors", run_search_detectors),
            ("add_detector", run_add_detector), ("remove_detector", run_remove_detector),
            ("calibrate_detector", run_calibrate_detector), ("clear_calibration", run_clear_calibration)):
        if getattr(args, name):
            return handler(args)
    return None


def split_detector_keys(raw):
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


def resolve_selected_detectors(raw):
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
    keys = split_detector_keys(raw)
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


def detector_registry_listing():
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
        rows = detector_registry_listing()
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
        print_error(e)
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
        print_error(f"{key} was not installed ({msg}).")
        for line in (status.get("log") or [])[-5:]:
            print(f"  {line}", file=sys.stderr)
    return 0 if ok else 1


def run_remove_detector(args):
    """Handler for ``check --remove-detector KEY``."""
    from refchecker.ai_detection import model_manager as mm
    entry = mm.get_detector(args.remove_detector)
    if not entry:
        print_error(f"unknown detector {args.remove_detector!r}.")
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
        print_error(e)
        return 1
    except Exception as e:  # noqa: BLE001 — engine load / scoring failure
        print_error(f"calibration failed: {e}")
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


def run_watermark_admin(args):
    """Paper-less watermark commands: list providers, save or remove a profile."""
    from refchecker import watermark
    from refchecker.watermark import profiles, providers

    if getattr(args, "save_watermark_profile", None):
        try:
            with open(os.path.expanduser(args.save_watermark_profile), "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except OSError as e:
            print_error(e)
            return 1
        except ValueError as e:  # not JSON, or not text
            place = f" (line {e.lineno}, column {e.colno})" if isinstance(e, json.JSONDecodeError) else ""
            print_error(f"{args.save_watermark_profile} is not valid JSON{place}. A profile looks like "
                        '{"name": "lab", "tokenizer": "...", "keys": [...], "ngram_len": 5}; see "Key profiles" in the README')
            return 1
        try:
            view = profiles.save_profile(data)
        except (OSError, ValueError) as e:  # ProfileError is a ValueError
            print_error(f"{args.save_watermark_profile}: {e}")
            return 1
        print(f"Stored watermark profile '{view['name']}' "
              f"({view['depth']} keys, fingerprint {view['fingerprint']}).")
        return 0

    if getattr(args, "remove_watermark_profile", None):
        try:
            removed = profiles.delete_profile(args.remove_watermark_profile)
        except profiles.ProfileError as e:
            print_error(e)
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
