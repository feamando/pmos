#!/usr/bin/env python3
"""
Voice Note Processor — turn a transcript into structured Brain entries via Claude Haiku.

Pipeline step 5 of the HelloAI "Whisper Flow" feature: takes a raw transcript
(from audio_transcriber.py), asks Claude Haiku 4.5 to extract decisions, action
items, and blockers, and routes each into Brain via the Confucius capture agent.

LLM synthesis stays with Claude (Anthropic-only, via the existing Bedrock bridge);
this tool never calls a non-Anthropic model. ASR is done upstream by Whisper.

Usage:
    python3 voice_note_processor.py --transcript /path/to/note.txt
    python3 voice_note_processor.py --text "Decision: ship X. Action: Bea to draft Y." --json
    python3 voice_note_processor.py --transcript note.txt --no-capture   # extract only, don't write Brain

Exit codes:
    0 success | 1 runtime error | 2 backend/dependency missing
"""

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Claude Haiku 4.5 on the EU Bedrock inference profile (matches model_bridge's eu.* convention).
HAIKU_MODEL_ID = os.getenv("HAIKU_MODEL_ID", "eu.anthropic.claude-haiku-4-5")

_EXTRACTION_PROMPT = """You are processing a transcribed voice note from a product manager.
Extract structured items. Return ONLY valid JSON, no prose, matching this schema:

{
  "summary": "<one sentence>",
  "decisions": [{"title": "...", "choice": "...", "rationale": "..."}],
  "actions": [{"text": "...", "owner": "<name or null>", "due": "<date or null>"}],
  "blockers": [{"text": "...", "owner": "<name or null>", "impact": "<short or null>"}],
  "entities": ["<person/project/system names mentioned>"]
}

Rules:
- Only extract items explicitly stated. Do not invent owners, dates, or rationale.
- If a category has nothing, use an empty array.
- Keep text concise and faithful to the transcript.

Transcript:
"""


# --- Config / Confucius import (three-tier, graceful) -----------------------
def _model_bridge():
    """Import invoke_claude from the base model bridge. None if unavailable."""
    try:
        from pm_os_base.tools.util.model_bridge import invoke_claude  # type: ignore
        return invoke_claude
    except ImportError:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "util"))
            from model_bridge import invoke_claude  # type: ignore
            return invoke_claude
        except ImportError:
            return None


def _confucius_path() -> Optional[Path]:
    p = Path(__file__).resolve().parent.parent / "session" / "confucius_agent.py"
    return p if p.exists() else None


# --- Core -------------------------------------------------------------------
def extract(text: str, verbose: bool = True) -> Dict[str, Any]:
    """Call Claude Haiku to extract structured items from a transcript.

    Returns the parsed dict. Raises RuntimeError on backend-missing or parse failure.
    """
    invoke_claude = _model_bridge()
    if invoke_claude is None:
        raise RuntimeError("model_bridge not importable; cannot reach Claude (install boto3, configure Bedrock).")

    # Pin Haiku for this invocation. model_bridge reads CLAUDE_MODEL_ID from env at call time.
    prev = os.environ.get("CLAUDE_MODEL_ID")
    os.environ["CLAUDE_MODEL_ID"] = HAIKU_MODEL_ID
    try:
        if verbose:
            print(f"Extracting with Haiku ({HAIKU_MODEL_ID})...")
        result = invoke_claude(_EXTRACTION_PROMPT + text, max_tokens=2048, temperature=0.0)
    finally:
        if prev is None:
            os.environ.pop("CLAUDE_MODEL_ID", None)
        else:
            os.environ["CLAUDE_MODEL_ID"] = prev

    if "error" in result:
        raise RuntimeError(f"Claude invocation failed: {result['error']}")

    raw = (result.get("response") or "").strip()
    # Strip markdown fences if the model wrapped the JSON.
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1] if "```" in raw[3:] else raw.strip("`")
        raw = raw[raw.find("{"):]
    try:
        parsed = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
    except (json.JSONDecodeError, ValueError) as e:
        raise RuntimeError(f"Could not parse Haiku JSON output: {e}")

    # Normalize keys.
    for key in ("decisions", "actions", "blockers", "entities"):
        parsed.setdefault(key, [])
    parsed.setdefault("summary", "")
    return parsed


def route_to_brain(extracted: Dict[str, Any], source: str = "", verbose: bool = True) -> Dict[str, int]:
    """Route extracted items into Brain via the Confucius capture agent.

    Best-effort: a missing/failing Confucius never raises. Returns counts captured.
    """
    counts = {"decisions": 0, "actions": 0, "blockers": 0}
    agent = _confucius_path()
    if agent is None:
        if verbose:
            print("(confucius_agent not found — skipped Brain routing)")
        return counts

    def _run(args: List[str]) -> bool:
        try:
            r = subprocess.run([sys.executable, str(agent), *args],
                               capture_output=True, text=True, timeout=30)
            return r.returncode == 0
        except Exception:
            return False

    ents = ",".join(extracted.get("entities", []))
    for d in extracted.get("decisions", []):
        if d.get("title") and d.get("choice"):
            if _run(["--capture", "decision", "--title", d["title"],
                     "--choice", d["choice"], "--rationale", d.get("rationale", "") or "(from voice note)"]):
                counts["decisions"] += 1
    for a in extracted.get("actions", []):
        if a.get("text"):
            extra = []
            if a.get("owner"): extra += ["--owner", a["owner"]]
            if a.get("due"): extra += ["--due", a["due"]]
            if _run(["--capture", "action", "--text", a["text"], *extra]):
                counts["actions"] += 1
    for b in extracted.get("blockers", []):
        if b.get("text"):
            extra = []
            if b.get("owner"): extra += ["--owner", b["owner"]]
            if b.get("impact"): extra += ["--impact", b["impact"]]
            if _run(["--capture", "blocker", "--text", b["text"], *extra]):
                counts["blockers"] += 1
    # Always leave a research breadcrumb pointing at the source transcript.
    if extracted.get("summary"):
        _run(["--capture", "research", "--title", "Voice note processed",
              "--finding", extracted["summary"], "--source", source,
              "--category", "internal", "--confidence", "medium",
              *(["--entities", ents] if ents else [])])
    if verbose:
        print(f"Routed to Brain: {counts['decisions']} decisions, "
              f"{counts['actions']} actions, {counts['blockers']} blockers")
    return counts


# --- CLI --------------------------------------------------------------------
def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description="Process a voice-note transcript into Brain via Claude Haiku.")
    parser.add_argument("--transcript", "-t", help="Path to a transcript .txt file")
    parser.add_argument("--text", help="Transcript text directly (alternative to --transcript)")
    parser.add_argument("--no-capture", action="store_true", help="Extract only; do not write to Brain")
    parser.add_argument("--json", action="store_true", help="Print extracted JSON to stdout")
    parser.add_argument("--quiet", action="store_true", help="Suppress progress output")
    args = parser.parse_args()

    if args.transcript:
        p = Path(args.transcript).expanduser()
        if not p.exists():
            print(f"Error: transcript not found: {p}", file=sys.stderr)
            return 1
        text = p.read_text(encoding="utf-8")
        source = str(p)
    elif args.text:
        text = args.text
        source = "inline"
    else:
        parser.error("provide --transcript or --text")

    if not text.strip():
        print("Error: empty transcript", file=sys.stderr)
        return 1

    try:
        extracted = extract(text, verbose=not args.quiet)
    except RuntimeError as e:
        msg = str(e)
        print(f"Error: {msg}", file=sys.stderr)
        return 2 if "not importable" in msg else 1

    if not args.no_capture:
        extracted["_routed"] = route_to_brain(extracted, source=source, verbose=not args.quiet)

    if args.json or args.quiet:
        print(json.dumps(extracted, ensure_ascii=False))
    elif not args.quiet:
        print(f"\nSummary: {extracted.get('summary')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
