"""Per-run usage accounting for the license telemetry (words + audio minutes).

The Google Sheet is the append-only source of truth: each finished run is sent
as its own event (see telemetry.send_event), so totals are summed server-side
and deleting local files cannot erase already-reported history. This module
only computes a run's words/minutes and keeps a small local state file:

  * install_id  -- random id generated once; if the state file is wiped a new
                   one appears against the same machine fingerprint, so a reset
                   is visible in the Sheet (tamper-evident, not tamper-proof).
  * run_seq     -- monotonic run counter (also resets visibly if wiped).
  * cum_words / cum_seconds -- local cache of totals, for the launch summary.
  * pending     -- events that could not be sent (offline); flushed next launch.

Everything here is pure stdlib and never raises out to the caller's hot path.
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any, Callable

STATE_NAME = "usage_state.json"
_BLANK = {"", "[BLANK_AUDIO]"}


def default_state_path(app_dir: Path) -> Path:
    return Path(app_dir) / STATE_NAME


# --- word counting ---------------------------------------------------------

def _is_blank(text: str) -> bool:
    return re.sub(r"\s+", " ", text.strip()).upper() in _BLANK


def _segments(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return []
    if isinstance(data, dict) and isinstance(data.get("segments"), list):
        return [s for s in data["segments"] if isinstance(s, dict)]
    if isinstance(data, list):
        return [s for s in data if isinstance(s, dict)]
    return []


def count_words(stt_dir: Path) -> int:
    """Total words across the run's transcripts, blank-audio segments skipped.

    Prefers the merged transcript JSON; falls back to per-channel transcripts.
    """
    stt_dir = Path(stt_dir)
    sources: list[Path] = []
    merged = stt_dir / "merged"
    if merged.is_dir():
        sources = sorted(merged.glob("*_merged.json"))
    if not sources:
        transcripts = stt_dir / "transcripts"
        if transcripts.is_dir():
            sources = sorted(transcripts.glob("*.json"))  # top level only
    total = 0
    for path in sources:
        for seg in _segments(path):
            text = str(seg.get("text") or "")
            if not _is_blank(text):
                total += len(text.split())
    return total


# --- audio length ----------------------------------------------------------

def audio_seconds(stt_dir: Path, probe: Callable[[Path], float | None]) -> float:
    """Length of the transcribed audio in seconds.

    Channels are recorded in parallel, so the session length is the longest
    channel, not their sum. `probe` returns a file's duration (or None).
    """
    stt_dir = Path(stt_dir)
    joined = stt_dir / "audio" / "joined"
    files = sorted(p for p in joined.glob("*") if p.is_file()) if joined.is_dir() else []
    if not files:
        audio = stt_dir / "audio"
        files = sorted(p for p in audio.glob("*") if p.is_file()) if audio.is_dir() else []
    best = 0.0
    for path in files:
        try:
            duration = probe(path)
        except Exception:
            duration = None
        if duration and duration > best:
            best = float(duration)
    return best


# --- local ledger state ----------------------------------------------------

def load_state(path: Path) -> dict[str, Any]:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(path: Path, state: dict[str, Any]) -> None:
    try:
        Path(path).write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception:
        pass  # telemetry bookkeeping must never break the app


def ensure_install_id(state: dict[str, Any]) -> str:
    install_id = state.get("install_id")
    if not install_id:
        install_id = uuid.uuid4().hex
        state["install_id"] = install_id
    return install_id


def record_run(state: dict[str, Any], words: int, seconds: float) -> dict[str, Any]:
    """Advance the counters for a finished run and return its ledger event."""
    seq = int(state.get("run_seq", 0)) + 1
    state["run_seq"] = seq
    state["cum_words"] = int(state.get("cum_words", 0)) + int(words)
    state["cum_seconds"] = float(state.get("cum_seconds", 0.0)) + float(seconds)
    return {
        "event": "run",
        "install_id": ensure_install_id(state),
        "run_seq": seq,
        "words": int(words),
        "audio_minutes": round(float(seconds) / 60.0, 2),
        "cum_words": state["cum_words"],
        "cum_minutes": round(state["cum_seconds"] / 60.0, 2),
    }


def launch_summary(state: dict[str, Any]) -> dict[str, Any]:
    """A 'launch' event carrying the totals retrieved from the last session."""
    return {
        "event": "launch",
        "install_id": ensure_install_id(state),
        "run_seq": int(state.get("run_seq", 0)),
        "words": 0,
        "audio_minutes": 0,
        "cum_words": int(state.get("cum_words", 0)),
        "cum_minutes": round(float(state.get("cum_seconds", 0.0)) / 60.0, 2),
    }


def queue_event(state: dict[str, Any], event: dict[str, Any]) -> None:
    state.setdefault("pending", []).append(event)


def take_pending(state: dict[str, Any]) -> list[dict[str, Any]]:
    pending = list(state.get("pending", []))
    state["pending"] = []
    return pending
