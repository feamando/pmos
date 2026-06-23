#!/usr/bin/env python3
"""
Audio Transcriber — local speech-to-text for PM-OS (faster-whisper backend).

Core base capability: turns audio (meeting recordings, voice notes) into text
so higher-level plugins (meeting capture, Confucius notes, session capture) can
synthesize it. Transcription is ASR only — all LLM synthesis stays with Claude.

Runs fully local (open-weights Whisper via faster-whisper / CTranslate2). No
audio leaves the machine; no third-party API key required.

Usage:
    python3 audio_transcriber.py --file /path/to/meeting.m4a
    python3 audio_transcriber.py --file note.mp3 --model small --language en
    python3 audio_transcriber.py --file rec.wav --json --out user/brain/Audio/transcripts
    python3 audio_transcriber.py --check        # verify backend + ffmpeg, no transcription

Outputs (default → <user>/brain/Audio/transcripts/):
    <stem>.txt   plain transcript
    <stem>.json  segments with start/end timestamps + metadata (when --json)

Exit codes:
    0 success | 1 runtime error | 2 backend/dependency missing
"""

import argparse
import json
import logging
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# --- Config / path resolution (three-tier import, graceful) -----------------
try:
    from pm_os_base.tools.core.config_loader import get_config
    from pm_os_base.tools.core.path_resolver import get_paths
except ImportError:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))
        from config_loader import get_config  # type: ignore
        from path_resolver import get_paths  # type: ignore
    except ImportError:
        get_config = None
        get_paths = None

SUPPORTED_EXTS = {".wav", ".mp3", ".m4a", ".mp4", ".webm", ".flac", ".ogg", ".aac"}

# faster-whisper config keys (config.yaml -> transcription:)
_DEFAULTS = {
    "model": "base",        # tiny | base | small | medium | large-v3
    "language": None,       # None = auto-detect
    "compute_type": "int8",  # int8 is fast + low-memory on Apple Silicon CPU
    "storage": "brain/Audio/transcripts",  # relative to <user>/
}


# --- Helpers ----------------------------------------------------------------
def _cfg() -> Dict[str, Any]:
    """Merge config.yaml transcription block over defaults. Never raises."""
    merged = dict(_DEFAULTS)
    if get_config is None:
        return merged
    try:
        block = get_config().get("transcription", {}) or {}
        for k, v in block.items():
            if v is not None:
                merged[k] = v
    except Exception:  # config optional — fall back to defaults
        pass
    return merged


def _user_dir() -> Optional[Path]:
    """Resolve <user>/ via path_resolver, then env, else None."""
    if get_paths is not None:
        try:
            return get_paths().user
        except Exception:
            pass
    env = os.environ.get("PM_OS_USER")
    return Path(env) if env else None


def _resolve_out_dir(out: Optional[str], cfg: Dict[str, Any]) -> Path:
    """Pick output directory: explicit --out > config storage > cwd fallback."""
    if out:
        return Path(out).expanduser()
    storage = cfg.get("storage", _DEFAULTS["storage"])
    storage_path = Path(storage).expanduser()
    if storage_path.is_absolute():
        return storage_path
    user = _user_dir()
    if user:
        return user / storage
    return Path.cwd() / storage


def check_backend(verbose: bool = True) -> Dict[str, Any]:
    """Verify the transcription backend. Readiness depends only on faster-whisper;
    audio decode goes through PyAV (bundled ffmpeg libs), so a system ffmpeg binary
    is optional and reported for information only."""
    status: Dict[str, Any] = {"faster_whisper": False, "pyav": False, "ffmpeg": False, "ready": False}
    try:
        import faster_whisper  # noqa: F401
        status["faster_whisper"] = True
        status["faster_whisper_version"] = getattr(faster_whisper, "__version__", "unknown")
    except ImportError:
        status["faster_whisper"] = False
    try:
        import av  # noqa: F401  (PyAV — faster-whisper's decoder)
        status["pyav"] = True
    except ImportError:
        status["pyav"] = False
    status["ffmpeg"] = shutil.which("ffmpeg") is not None  # informational only
    # Ready as long as faster-whisper imports; it pulls in PyAV for decode.
    status["ready"] = status["faster_whisper"]
    if verbose:
        fw = (f"OK ({status.get('faster_whisper_version')})"
              if status["faster_whisper"] else "MISSING")
        print(f"faster-whisper: {fw}")
        print(f"PyAV decoder:   {'OK' if status['pyav'] else 'MISSING'}")
        print(f"ffmpeg (system): {'OK' if status['ffmpeg'] else 'not found (optional — PyAV handles decode)'}")
        if not status["ready"]:
            print("\nNot ready. Install:")
            print("  pip install faster-whisper>=1.2.1")
        else:
            print("\nReady to transcribe.")
    return status


def _capture_to_confucius(result: Dict[str, Any], verbose: bool = True) -> Optional[str]:
    """Drop a factual breadcrumb into Confucius (an observation) pointing at the
    transcript. ASR-level fact only — synthesis stays with Claude downstream.

    Best-effort: a missing/failed Confucius agent never fails transcription.
    Returns the confucius note id, or None.
    """
    agent = Path(__file__).resolve().parent.parent / "session" / "confucius_agent.py"
    if not agent.exists():
        if verbose:
            print("(confucius_agent not found — skipped capture)")
        return None
    name = Path(result.get("file", "audio")).name
    dur = result.get("duration", 0)
    lang = result.get("language", "?")
    text = (f"Transcribed audio '{name}' ({dur:.0f}s, {lang}) -> "
            f"{result.get('txt_path', '')}")
    try:
        proc = subprocess.run(
            [sys.executable, str(agent), "--capture", "observation",
             "--text", text, "--source", result.get("txt_path", ""), "--json"],
            capture_output=True, text=True, timeout=30,
        )
        if proc.returncode == 0:
            try:
                note = json.loads(proc.stdout)
                if verbose:
                    print(f"Captured to Confucius: [{note.get('id')}]")
                return note.get("id")
            except json.JSONDecodeError:
                return None
        if verbose:
            print(f"(confucius capture failed: {proc.stderr.strip()[:120]})")
    except Exception as e:
        if verbose:
            print(f"(confucius capture skipped: {e})")
    return None


# --- Core transcription -----------------------------------------------------
def transcribe(
    file_path: Path,
    model: Optional[str] = None,
    language: Optional[str] = None,
    compute_type: Optional[str] = None,
    out_dir: Optional[Path] = None,
    write_json: bool = False,
    capture: bool = False,
    verbose: bool = True,
) -> Dict[str, Any]:
    """
    Transcribe one audio file locally.

    Returns a dict: {success, file, text, txt_path, json_path, language,
                     duration, segments, model, confucius_id}
    Raises RuntimeError on backend-missing or transcription failure so callers
    (pipeline action / CLI) can surface a clean error.

    If capture=True, also drops a factual breadcrumb into Confucius (best-effort).
    """
    cfg = _cfg()
    model = model or cfg["model"]
    language = language if language is not None else cfg["language"]
    compute_type = compute_type or cfg["compute_type"]

    if not file_path.exists():
        raise RuntimeError(f"Audio file not found: {file_path}")
    if file_path.suffix.lower() not in SUPPORTED_EXTS:
        raise RuntimeError(
            f"Unsupported audio format '{file_path.suffix}'. "
            f"Supported: {', '.join(sorted(SUPPORTED_EXTS))}"
        )

    try:
        from faster_whisper import WhisperModel
    except ImportError as e:
        raise RuntimeError(
            "faster-whisper not installed. Run: pip install faster-whisper>=1.2.1"
        ) from e

    # NOTE: faster-whisper >=1.2 decodes audio via PyAV (bundled ffmpeg libraries),
    # so a system `ffmpeg` binary is NOT required. We intentionally do not gate on it.

    out_dir = out_dir or _resolve_out_dir(None, cfg)
    out_dir.mkdir(parents=True, exist_ok=True)

    if verbose:
        logger.info("Loading Whisper model '%s' (compute_type=%s)...", model, compute_type)
        print(f"Loading model '{model}' (first run downloads weights)...")

    # CPU is the safe default on Apple Silicon; CTranslate2 picks Accelerate.
    wmodel = WhisperModel(model, device="cpu", compute_type=compute_type)

    if verbose:
        print(f"Transcribing {file_path.name}...")

    segments_iter, info = wmodel.transcribe(
        str(file_path),
        language=language,
        vad_filter=True,  # skip silence — faster, cleaner output
    )

    segments: List[Dict[str, Any]] = []
    text_parts: List[str] = []
    for seg in segments_iter:
        segments.append({
            "start": round(seg.start, 2),
            "end": round(seg.end, 2),
            "text": seg.text.strip(),
        })
        text_parts.append(seg.text.strip())
        if verbose:
            print(f"  [{seg.start:6.1f}s] {seg.text.strip()}")

    full_text = "\n".join(text_parts).strip()
    stem = file_path.stem
    txt_path = out_dir / f"{stem}.txt"
    txt_path.write_text(full_text + "\n", encoding="utf-8")

    result: Dict[str, Any] = {
        "success": True,
        "file": str(file_path),
        "text": full_text,
        "txt_path": str(txt_path),
        "json_path": None,
        "language": info.language,
        "language_probability": round(info.language_probability, 3),
        "duration": round(info.duration, 2),
        "segments": segments,
        "model": model,
        "confucius_id": None,
    }

    if write_json:
        json_path = out_dir / f"{stem}.json"
        payload = {
            "file": str(file_path),
            "transcribed_at": datetime.now(timezone.utc).isoformat(),
            "model": model,
            "language": info.language,
            "language_probability": round(info.language_probability, 3),
            "duration": round(info.duration, 2),
            "segments": segments,
            "text": full_text,
        }
        json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        result["json_path"] = str(json_path)

    if verbose:
        print(f"\nTranscript: {txt_path}")
        if result["json_path"]:
            print(f"Segments:   {result['json_path']}")
        print(f"Language: {info.language} ({info.language_probability:.0%}) | "
              f"Duration: {info.duration:.0f}s | Segments: {len(segments)}")

    if capture:
        result["confucius_id"] = _capture_to_confucius(result, verbose=verbose)

    return result


# --- CLI --------------------------------------------------------------------
def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(
        description="Local audio transcription for PM-OS (faster-whisper)."
    )
    parser.add_argument("--file", "-f", help="Path to audio file")
    parser.add_argument("--model", "-m", help="Whisper model: tiny|base|small|medium|large-v3")
    parser.add_argument("--language", "-l", help="Language code (e.g. en). Omit to auto-detect.")
    parser.add_argument("--compute-type", help="int8|int8_float16|float16|float32")
    parser.add_argument("--out", "-o", help="Output directory (default: <user>/brain/Audio/transcripts)")
    parser.add_argument("--json", action="store_true", help="Also write timestamped JSON segments")
    parser.add_argument("--capture", action="store_true",
                        help="Drop a factual breadcrumb into Confucius pointing at the transcript")
    parser.add_argument("--check", action="store_true", help="Check backend + ffmpeg, then exit")
    parser.add_argument("--quiet", action="store_true", help="Suppress progress output")
    args = parser.parse_args()

    if args.check:
        status = check_backend(verbose=True)
        return 0 if status["ready"] else 2

    if not args.file:
        parser.error("--file is required (or use --check)")

    try:
        result = transcribe(
            Path(args.file).expanduser(),
            model=args.model,
            language=args.language,
            compute_type=args.compute_type,
            out_dir=Path(args.out).expanduser() if args.out else None,
            write_json=args.json,
            capture=args.capture,
            verbose=not args.quiet,
        )
    except RuntimeError as e:
        msg = str(e)
        print(f"Error: {msg}", file=sys.stderr)
        # dependency-missing → exit 2; other runtime → exit 1
        return 2 if ("not installed" in msg or "ffmpeg not found" in msg) else 1
    except Exception as e:  # unexpected
        print(f"Unexpected error: {e}", file=sys.stderr)
        return 1

    if args.quiet:
        print(json.dumps({k: result[k] for k in ("success", "txt_path", "json_path",
                                                  "language", "duration", "confucius_id")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
