#!/usr/bin/env python3
"""
Local speech-to-text orchestration for FTR/TRM recordings.

This script intentionally reuses ftr_trm_converter.py for TRM decoding. The
default path converts TRM chunks to joined split-channel FLAC files, then runs
one speech-to-text pass per channel and writes JSON, TXT, SRT, and VTT outputs.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Sequence

from ftr_trm_converter import describe_exit_code, isolated_subprocess_kwargs


LOG = logging.getLogger("ftr-trm-stt")

AUDIO_SUFFIXES = {".flac", ".wav", ".mp3", ".m4a", ".ogg", ".opus"}
STATIC_FFMPEG = Path("/tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffmpeg")
STATIC_FFPROBE = Path("/tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffprobe")
BUNDLED_MODEL_NAMES = (
    "ggml-large-v3.bin",
    "ggml-medium.en.bin",
    "ggml-small.en.bin",
    "ggml-base.en.bin",
)
DEFAULT_SECTION_MINUTES = 15


class PipelineError(RuntimeError):
    """Expected CLI failure with a user-facing message."""


@dataclass(frozen=True)
class AudioJob:
    path: Path
    channel: int | None
    label: str
    offset_seconds: float = 0.0
    part: int | None = None
    channel_stem: str | None = None


@dataclass
class Transcript:
    source: Path
    channel: int | None
    label: str
    segments: list[dict[str, Any]]
    metadata: dict[str, Any]
    part: int | None = None
    channel_stem: str | None = None


@dataclass
class RunTiming:
    session: str
    engine: str
    model: str
    started_at: str
    finished_at: str | None
    total_elapsed_seconds: float
    jobs: list[dict[str, Any]]


def clean_stream(text: str) -> str:
    lines: list[str] = []
    previous = None
    for raw_line in text.replace("\r", "\n").splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        if line == previous:
            continue
        previous = line
        lines.append(line)
    return "\n".join(lines)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def format_duration(seconds: float) -> str:
    seconds = max(0.0, seconds)
    whole = int(round(seconds))
    hours, remainder = divmod(whole, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours}h {minutes:02d}m {secs:02d}s"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def eta_text(seconds_from_now: float) -> str:
    eta = datetime.now().astimezone() + timedelta(seconds=max(0.0, seconds_from_now))
    return eta.strftime("%H:%M:%S %Z")


def tail_text(text: str, limit: int = 4000) -> str:
    text = clean_stream(text)
    if len(text) <= limit:
        return text
    return "...\n" + text[-limit:]


def run_command(args: Sequence[str | Path], *, label: str) -> subprocess.CompletedProcess[str]:
    rendered = shlex.join(str(part) for part in args)
    LOG.info("running %s: %s", label, rendered)
    try:
        completed = subprocess.run(
            [str(part) for part in args],
            check=False,
            capture_output=True,
            text=True,
            **isolated_subprocess_kwargs(),
        )
    except FileNotFoundError as exc:
        raise PipelineError(f"{label} executable not found: {args[0]}") from exc

    if completed.stdout and LOG.isEnabledFor(logging.DEBUG):
        LOG.debug("%s stdout:\n%s", label, clean_stream(completed.stdout))
    if completed.stderr and LOG.isEnabledFor(logging.DEBUG):
        LOG.debug("%s stderr:\n%s", label, clean_stream(completed.stderr))

    if completed.returncode != 0:
        stderr = tail_text(completed.stderr) or "no stderr"
        raise PipelineError(f"{describe_exit_code(label, completed.returncode)}:\n{stderr}")
    return completed


def is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def resource_dir() -> Path:
    """Return the source directory, or PyInstaller's unpacked resource dir."""
    bundled = getattr(sys, "_MEIPASS", None)
    if bundled:
        return Path(bundled)
    return Path(__file__).resolve().parent


def app_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def candidate_tool_names(name: str) -> list[str]:
    names = [name]
    if os.name == "nt" and not name.lower().endswith(".exe"):
        names.append(f"{name}.exe")
    return names


def bundled_tool(name: str) -> Path | None:
    for base in (app_dir(), resource_dir()):
        for tool_name in candidate_tool_names(name):
            for candidate in (
                base / tool_name,
                base / "bin" / tool_name,
                base / "tools" / tool_name,
            ):
                if is_executable(candidate):
                    return candidate
    return None


def default_tool(name: str, static_path: Path) -> str:
    bundled = bundled_tool(name)
    if bundled:
        return str(bundled)

    resolved = shutil.which(name)
    if resolved:
        return resolved
    if is_executable(static_path):
        return str(static_path)
    return name


def default_work_dir(input_path: Path, audio_only: bool) -> Path:
    if audio_only:
        base = input_path if input_path.is_dir() else input_path.parent
        return base / "stt"
    if input_path.is_dir():
        return input_path / "stt"
    return input_path.parent / f"{input_path.stem}_stt"


def default_converter_path() -> Path:
    return resource_dir() / "ftr_trm_converter.py"


def run_converter(argv: Sequence[str | Path]) -> None:
    module = importlib.import_module("ftr_trm_converter")
    exit_code = module.main([str(part) for part in argv])
    if exit_code != 0:
        raise PipelineError(f"TRM audio conversion failed with exit code {exit_code}")


def bundled_model() -> Path | None:
    for base in (app_dir(), resource_dir()):
        models_dir = base / "models"
        for name in BUNDLED_MODEL_NAMES:
            candidate = models_dir / name
            if candidate.is_file():
                return candidate
    return None


def resolve_whisper_cpp_model(value: str) -> str:
    path = Path(value)
    if path.is_file():
        return str(path)

    bundled = bundled_model()
    if bundled and value in {"default", ""}:
        return str(bundled)
    return value


def infer_session_name(input_path: Path, audio_jobs: Sequence[AudioJob] | None = None) -> str:
    if audio_jobs:
        prefixes: list[str] = []
        for job in audio_jobs:
            match = re.match(r"(?P<prefix>.+?)_ch\d+(?:_part\d+)?$", job.path.stem)
            if match:
                prefixes.append(match.group("prefix"))
        if prefixes and len(set(prefixes)) == 1:
            return prefixes[0]

        stereo_prefixes: list[str] = []
        for job in audio_jobs:
            match = re.match(r"(?P<prefix>.+?)_stereo(?:_part\d+)?$", job.path.stem)
            if match:
                stereo_prefixes.append(match.group("prefix"))
        if stereo_prefixes and len(set(stereo_prefixes)) == 1:
            return stereo_prefixes[0]

    if input_path.is_dir():
        if input_path.name == "joined" and input_path.parent.name:
            return input_path.parent.name
        return input_path.name
    return input_path.stem


def discover_audio_files(input_path: Path, *, suffix: str | None = None, split_only: bool = False) -> list[Path]:
    expected_suffix = f".{suffix.lower().lstrip('.')}" if suffix else None
    if input_path.is_file():
        candidates = [input_path]
    elif input_path.is_dir():
        candidates = [path for path in input_path.iterdir() if path.is_file()]
    else:
        raise PipelineError(f"input path does not exist: {input_path}")

    files: list[Path] = []
    for path in candidates:
        suffix_lower = path.suffix.lower()
        if suffix_lower not in AUDIO_SUFFIXES:
            continue
        if expected_suffix and suffix_lower != expected_suffix:
            continue
        if split_only and not re.search(r"_ch\d+(?:_part\d+)?$", path.stem):
            continue
        files.append(path)

    files.sort(key=lambda path: path.name)
    if not files:
        details = f" with suffix {expected_suffix}" if expected_suffix else ""
        split_note = " matching *_chNN" if split_only else ""
        raise PipelineError(f"no audio files{details}{split_note} found in: {input_path}")
    return files


def channel_from_path(path: Path, fallback: int) -> tuple[int | None, str]:
    match = re.search(r"_ch(?P<channel>\d+)(?:_part\d+)?$", path.stem)
    if match:
        channel = int(match.group("channel"))
        return channel, f"channel_{channel}"

    if re.search(r"_stereo(?:_part\d+)?$", path.stem):
        return None, "stereo"

    LOG.warning("%s has no _chNN suffix; assigning channel_%d by sort order", path.name, fallback)
    return fallback, f"channel_{fallback}"


def probe_duration(path: Path, ffprobe: str) -> float | None:
    """Return the audio duration in seconds, or None if it cannot be probed."""
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                str(path),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            **isolated_subprocess_kwargs(),
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        LOG.warning("could not probe duration of %s: %s", path.name, exc)
        return None
    try:
        return float(proc.stdout.strip())
    except ValueError:
        return None


def cut_section(ffmpeg: str, src: Path, dest: Path, start: float, duration: int) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    # Stream copy (-c copy) does not reliably trim FLAC here, so re-encode.
    # FLAC/PCM are lossless, and -ss after -i gives a sample-accurate cut so the
    # section's local timestamps line up exactly with its offset.
    codec = "pcm_s16le" if dest.suffix.lower() == ".wav" else "flac"
    run_command(
        [
            ffmpeg,
            "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-i", str(src),
            "-ss", f"{start:.3f}",
            "-t", str(duration),
            "-c:a", codec,
            str(dest),
        ],
        label=f"split section {dest.name}",
    )
    if not dest.is_file() or dest.stat().st_size == 0:
        raise PipelineError(f"failed to create audio section {dest}")


def make_audio_jobs(
    audio_files: Sequence[Path],
    *,
    sections_dir: Path,
    ffmpeg: str,
    ffprobe: str,
    section_seconds: int,
    overwrite: bool,
) -> list[AudioJob]:
    """One job per channel file, but split channels longer than section_seconds.

    Each produced section keeps a time offset so its transcript timestamps can
    be shifted back onto the full-session timeline.
    """
    jobs: list[AudioJob] = []
    for index, path in enumerate(audio_files, 1):
        channel, label = channel_from_path(path, index)
        stem = path.stem
        duration = probe_duration(path, ffprobe) if section_seconds > 0 else None

        if not section_seconds or duration is None or duration <= section_seconds + 0.5:
            if section_seconds and duration is None:
                LOG.warning("%s: could not determine length; transcribing whole file", path.name)
            jobs.append(AudioJob(path=path, channel=channel, label=label, channel_stem=stem))
            continue

        n_parts = math.ceil(duration / section_seconds)
        LOG.info(
            "splitting %s (%s) into %d sections of up to %d min",
            path.name, format_duration(duration), n_parts, section_seconds // 60,
        )
        for part in range(1, n_parts + 1):
            start = float((part - 1) * section_seconds)
            dest = sections_dir / f"{stem}_part{part:02d}{path.suffix}"
            if dest.is_file() and dest.stat().st_size > 0 and not overwrite:
                LOG.info("  reusing existing section %s", dest.name)
            else:
                cut_section(ffmpeg, path, dest, start, section_seconds)
            jobs.append(
                AudioJob(
                    path=dest,
                    channel=channel,
                    label=label,
                    offset_seconds=start,
                    part=part,
                    channel_stem=stem,
                )
            )
    return jobs


def section_seconds_from_args(args: argparse.Namespace) -> int:
    minutes = getattr(args, "section_minutes", DEFAULT_SECTION_MINUTES)
    if not minutes or minutes <= 0:
        return 0
    return int(round(minutes * 60))


def prepare_audio(args: argparse.Namespace, input_path: Path, work_dir: Path) -> list[AudioJob]:
    ffmpeg = args.ffmpeg or default_tool("ffmpeg", STATIC_FFMPEG)
    ffprobe = args.ffprobe or default_tool("ffprobe", STATIC_FFPROBE)
    section_seconds = section_seconds_from_args(args)
    sections_dir = work_dir / "audio" / "sections"

    if args.audio_only:
        files = discover_audio_files(input_path, suffix=None, split_only=False)
        return make_audio_jobs(
            files,
            sections_dir=sections_dir,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            section_seconds=section_seconds,
            overwrite=args.overwrite,
        )

    converter = Path(args.converter) if args.converter else None
    if converter and not converter.is_file():
        raise PipelineError(f"converter script not found: {converter}")

    audio_dir = work_dir / "audio"

    converter_args: list[str | Path] = [
        "convert",
        input_path,
        "--join",
        "--mode",
        args.mode,
        "--format",
        args.format,
        "-o",
        audio_dir,
        "--session-name",
        args.session_name or infer_session_name(input_path),
        "--decoder",
        args.decoder,
        "--ffmpeg",
        ffmpeg,
        "--ffprobe",
        ffprobe,
    ]
    if args.overwrite:
        converter_args.append("--overwrite")
    if args.cleanup:
        converter_args.append("--cleanup")
    if args.verbose:
        converter_args.append("--verbose")

    if converter:
        run_command([sys.executable, converter, *converter_args], label="TRM audio conversion")
    else:
        run_converter(converter_args)

    joined_dir = audio_dir / "joined"
    files = discover_audio_files(
        joined_dir,
        suffix=args.format,
        split_only=args.mode == "split",
    )
    return make_audio_jobs(
        files,
        sections_dir=sections_dir,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        section_seconds=section_seconds,
        overwrite=args.overwrite,
    )


def normalize_language(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip()
    if not normalized or normalized.lower() in {"auto", "none", "detect"}:
        return None
    return normalized


class FasterWhisperEngine:
    def __init__(self, args: argparse.Namespace) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise PipelineError(
                "faster-whisper is not installed. Install it in a Python environment "
                "and rerun, for example: python3 -m pip install faster-whisper"
            ) from exc

        self.args = args
        self.model_name = "large-v3" if args.model == "default" else args.model
        try:
            self.model = WhisperModel(
                self.model_name,
                device=args.device,
                compute_type=args.compute_type,
            )
        except Exception as exc:
            raise PipelineError(f"failed to load faster-whisper model {self.model_name!r}: {exc}") from exc

    def transcribe(self, audio: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        language = normalize_language(self.args.language)
        segments_iter, info = self.model.transcribe(
            str(audio),
            language=language,
            vad_filter=self.args.vad_filter,
            beam_size=self.args.beam_size,
            word_timestamps=self.args.word_timestamps,
        )

        rows: list[dict[str, Any]] = []
        for segment in segments_iter:
            text = (segment.text or "").strip()
            if not text:
                continue

            row: dict[str, Any] = {
                "start": round(float(segment.start), 3),
                "end": round(float(segment.end), 3),
                "text": text,
                "confidence": None,
            }
            avg_logprob = getattr(segment, "avg_logprob", None)
            no_speech_prob = getattr(segment, "no_speech_prob", None)
            if avg_logprob is not None:
                row["avg_logprob"] = float(avg_logprob)
            if no_speech_prob is not None:
                row["no_speech_prob"] = float(no_speech_prob)

            words = getattr(segment, "words", None)
            if words:
                row["words"] = [
                    {
                        "start": round(float(word.start), 3),
                        "end": round(float(word.end), 3),
                        "word": word.word,
                        "probability": float(word.probability)
                        if getattr(word, "probability", None) is not None
                        else None,
                    }
                    for word in words
                ]
            rows.append(row)

        metadata = {
            "language": getattr(info, "language", language),
            "language_probability": getattr(info, "language_probability", None),
            "duration": getattr(info, "duration", None),
        }
        return rows, metadata


def parse_timestamp(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)

    text = str(value).strip()
    if not text:
        return None

    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)

    normalized = text.replace(",", ".")
    parts = normalized.split(":")
    try:
        if len(parts) == 3:
            hours = float(parts[0])
            minutes = float(parts[1])
            seconds = float(parts[2])
            return hours * 3600 + minutes * 60 + seconds
        if len(parts) == 2:
            minutes = float(parts[0])
            seconds = float(parts[1])
            return minutes * 60 + seconds
    except ValueError:
        return None
    return None


def segment_from_whisper_cpp_item(item: dict[str, Any]) -> dict[str, Any] | None:
    text = str(item.get("text") or "").strip()
    if not text:
        return None

    start = parse_timestamp(item.get("start") or item.get("from"))
    end = parse_timestamp(item.get("end") or item.get("to"))

    timestamps = item.get("timestamps")
    if isinstance(timestamps, dict):
        start = start if start is not None else parse_timestamp(timestamps.get("from"))
        end = end if end is not None else parse_timestamp(timestamps.get("to"))

    offsets = item.get("offsets")
    if isinstance(offsets, dict):
        if start is None and offsets.get("from") is not None:
            start = float(offsets["from"]) / 1000.0
        if end is None and offsets.get("to") is not None:
            end = float(offsets["to"]) / 1000.0

    if start is None or end is None:
        return None

    return {
        "start": round(float(start), 3),
        "end": round(float(end), 3),
        "text": text,
        "confidence": None,
    }


def extract_whisper_cpp_segments(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        candidates = payload.get("transcription") or payload.get("segments") or payload.get("results")
    else:
        candidates = payload

    if not isinstance(candidates, list):
        raise PipelineError("whisper.cpp JSON did not contain a transcription/segments list")

    rows: list[dict[str, Any]] = []
    for item in candidates:
        if not isinstance(item, dict):
            continue
        row = segment_from_whisper_cpp_item(item)
        if row:
            rows.append(row)
    return rows


class WhisperCppEngine:
    def __init__(self, args: argparse.Namespace, temp_root: Path) -> None:
        self.args = args
        self.temp_root = temp_root
        binary = default_tool(args.whisper_cpp_bin, Path(args.whisper_cpp_bin))
        self.binary = binary
        self.model = resolve_whisper_cpp_model(args.model)

        if not Path(self.model).is_file():
            raise PipelineError(
                "whisper.cpp requires --model to be a local ggml model file, "
                f"not {args.model!r}. Put a model such as ggml-base.en.bin in the app's models directory "
                "or pass --model C:\\path\\to\\model.bin."
            )

    def transcribe(self, audio: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        with tempfile.TemporaryDirectory(prefix="whisper_cpp_", dir=self.temp_root) as tmp:
            output_base = Path(tmp) / audio.stem
            cmd: list[str | Path] = [
                self.binary,
                "-m",
                self.model,
                "-f",
                audio,
                "-of",
                output_base,
                "-oj",
            ]
            if self.args.threads:
                cmd.extend(["-t", str(self.args.threads)])
            language = normalize_language(self.args.language)
            if language:
                cmd.extend(["-l", language])
            run_command(cmd, label=f"whisper.cpp STT ({audio.name})")

            json_files = sorted(Path(tmp).glob("*.json"))
            if not json_files:
                raise PipelineError(f"whisper.cpp produced no JSON output for {audio}")
            with json_files[0].open("r", encoding="utf-8") as handle:
                payload = json.load(handle)

        return extract_whisper_cpp_segments(payload), {
            "language": language,
            "model": self.model,
            "threads": self.args.threads,
        }


def make_engine(args: argparse.Namespace, work_dir: Path) -> Any:
    temp_root = work_dir / ".tmp"
    temp_root.mkdir(parents=True, exist_ok=True)
    if args.engine == "faster-whisper":
        return FasterWhisperEngine(args)
    if args.engine == "whisper.cpp":
        return WhisperCppEngine(args, temp_root)
    raise PipelineError(f"unsupported engine: {args.engine}")


def resolved_model_name(args: argparse.Namespace, engine: Any) -> str:
    if hasattr(engine, "model"):
        return str(getattr(engine, "model"))
    if hasattr(engine, "model_name"):
        return str(getattr(engine, "model_name"))
    return str(args.model)


def seconds_to_srt_time(value: float) -> str:
    milliseconds = int(round(value * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def seconds_to_vtt_time(value: float) -> str:
    return seconds_to_srt_time(value).replace(",", ".")


def seconds_to_text_time(value: float) -> str:
    return seconds_to_vtt_time(value)


def transcript_paths(transcripts_dir: Path, stem: str) -> list[Path]:
    return [
        transcripts_dir / f"{stem}.json",
        transcripts_dir / f"{stem}.txt",
        transcripts_dir / f"{stem}.srt",
        transcripts_dir / f"{stem}.vtt",
    ]


def merged_paths(merged_dir: Path, session_name: str) -> list[Path]:
    return [
        merged_dir / f"{session_name}_merged.json",
        merged_dir / f"{session_name}_merged.txt",
        merged_dir / f"{session_name}_merged.srt",
        merged_dir / f"{session_name}_merged.vtt",
    ]


def postprocessed_merged_txt_path(merged_dir: Path, session_name: str) -> Path:
    return merged_dir / f"{session_name}_merged_postprocessed.txt"


def ensure_can_write(paths: Iterable[Path], overwrite: bool) -> None:
    if overwrite:
        return
    existing = [path for path in paths if path.exists()]
    if existing:
        formatted = "\n".join(f"  {path}" for path in existing[:20])
        extra = "" if len(existing) <= 20 else f"\n  ... and {len(existing) - 20} more"
        raise PipelineError(
            "refusing to overwrite existing transcript output(s); pass --overwrite to replace:\n"
            f"{formatted}{extra}"
        )


def verify_outputs(paths: Iterable[Path], context: str, *, allow_zero: bool = False) -> None:
    bad = [
        path
        for path in paths
        if not path.exists() or (path.stat().st_size == 0 and not allow_zero)
    ]
    if bad:
        formatted = "\n".join(f"  {path}" for path in bad)
        raise PipelineError(f"{context} produced missing or zero-byte output(s):\n{formatted}")


def transcript_json_payload(transcript: Transcript, args: argparse.Namespace) -> dict[str, Any]:
    return {
        "source": transcript.source.name,
        "source_path": str(transcript.source),
        "channel": transcript.channel,
        "speaker": transcript.label,
        "engine": args.engine,
        "model": args.model,
        "language": args.language,
        "metadata": transcript.metadata,
        "segments": transcript.segments,
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def write_txt(path: Path, segments: Sequence[dict[str, Any]], *, label: str | None = None) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for segment in segments:
            segment_label = label if label is not None else segment.get("speaker")
            prefix = f"{segment_label}: " if segment_label else ""
            handle.write(
                f"[{seconds_to_text_time(float(segment['start']))} - "
                f"{seconds_to_text_time(float(segment['end']))}] "
                f"{prefix}{segment['text']}\n"
            )


def is_blank_audio_text(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text.strip()).upper()
    return normalized in {"", "[BLANK_AUDIO]"}


def segment_label(segment: dict[str, Any]) -> str | None:
    speaker = segment.get("speaker")
    if speaker:
        return str(speaker)
    channel = segment.get("channel")
    if channel is not None:
        return f"channel_{channel}"
    return None


def compact_merged_text_segments(segments: Sequence[dict[str, Any]]) -> list[dict[str, str | None]]:
    compacted: list[dict[str, str | None]] = []
    for segment in segments:
        text = str(segment.get("text") or "").strip()
        if is_blank_audio_text(text):
            continue

        label = segment_label(segment)
        if compacted and compacted[-1]["label"] == label:
            compacted[-1]["text"] = f"{compacted[-1]['text']} {text}"
        else:
            compacted.append({"label": label, "text": text})
    return compacted


def write_compacted_merged_txt(path: Path, segments: Sequence[dict[str, Any]]) -> list[dict[str, str | None]]:
    rows = compact_merged_text_segments(segments)
    with path.open("w", encoding="utf-8") as handle:
        for row in rows:
            prefix = f"{row['label']}: " if row["label"] else ""
            handle.write(f"{prefix}{row['text']}\n")
    return rows


def write_srt(path: Path, segments: Sequence[dict[str, Any]], *, label: str | None = None) -> None:
    with path.open("w", encoding="utf-8") as handle:
        for index, segment in enumerate(segments, 1):
            segment_label = label if label is not None else segment.get("speaker")
            prefix = f"{segment_label}: " if segment_label else ""
            handle.write(f"{index}\n")
            handle.write(
                f"{seconds_to_srt_time(float(segment['start']))} --> "
                f"{seconds_to_srt_time(float(segment['end']))}\n"
            )
            handle.write(f"{prefix}{segment['text']}\n\n")


def write_vtt(path: Path, segments: Sequence[dict[str, Any]], *, label: str | None = None) -> None:
    with path.open("w", encoding="utf-8") as handle:
        handle.write("WEBVTT\n\n")
        for segment in segments:
            segment_label = label if label is not None else segment.get("speaker")
            prefix = f"{segment_label}: " if segment_label else ""
            handle.write(
                f"{seconds_to_vtt_time(float(segment['start']))} --> "
                f"{seconds_to_vtt_time(float(segment['end']))}\n"
            )
            handle.write(f"{prefix}{segment['text']}\n\n")


def write_transcript_outputs(
    transcript: Transcript,
    transcripts_dir: Path,
    args: argparse.Namespace,
) -> list[Path]:
    transcripts_dir.mkdir(parents=True, exist_ok=True)
    paths = transcript_paths(transcripts_dir, transcript.source.stem)
    ensure_can_write(paths, args.overwrite)

    payload = transcript_json_payload(transcript, args)
    write_json(paths[0], payload)
    write_txt(paths[1], transcript.segments)
    write_srt(paths[2], transcript.segments)
    write_vtt(paths[3], transcript.segments)
    verify_outputs(
        paths,
        f"transcript write for {transcript.source.name}",
        allow_zero=not transcript.segments and args.allow_empty,
    )
    return paths


def merged_segments(transcripts: Sequence[Transcript]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for transcript in transcripts:
        for segment in transcript.segments:
            merged.append(
                {
                    "start": float(segment["start"]),
                    "end": float(segment["end"]),
                    "channel": transcript.channel,
                    "speaker": transcript.label,
                    "text": segment["text"],
                }
            )
    merged.sort(key=lambda item: (item["start"], item["channel"] if item["channel"] is not None else 0))
    return merged


def write_merged_outputs(
    transcripts: Sequence[Transcript],
    merged_dir: Path,
    session_name: str,
    args: argparse.Namespace,
) -> list[Path]:
    merged_dir.mkdir(parents=True, exist_ok=True)
    paths = merged_paths(merged_dir, session_name)
    postprocessed_txt = postprocessed_merged_txt_path(merged_dir, session_name)
    ensure_can_write([*paths, postprocessed_txt], args.overwrite)

    rows = merged_segments(transcripts)
    channel_values = sorted(
        {
            transcript.channel
            for transcript in transcripts
            if transcript.channel is not None
        }
    )
    payload = {
        "session": session_name,
        "channels": channel_values,
        "engine": args.engine,
        "model": args.model,
        "language": args.language,
        "segments": rows,
    }

    write_json(paths[0], payload)
    write_txt(paths[1], rows, label=None)
    write_srt(paths[2], rows, label=None)
    write_vtt(paths[3], rows, label=None)
    postprocessed_rows = write_compacted_merged_txt(postprocessed_txt, rows)
    verify_outputs(
        paths,
        "merged transcript write",
        allow_zero=not rows and args.allow_empty,
    )
    verify_outputs(
        [postprocessed_txt],
        "post-processed merged TXT write",
        allow_zero=not postprocessed_rows,
    )
    return [*paths, postprocessed_txt]


def timing_path(work_dir: Path) -> Path:
    return work_dir / "timing.json"


def write_timing_output(work_dir: Path, timing: RunTiming, args: argparse.Namespace) -> Path:
    path = timing_path(work_dir)
    ensure_can_write([path], args.overwrite)
    write_json(
        path,
        {
            "session": timing.session,
            "engine": timing.engine,
            "model": timing.model,
            "started_at": timing.started_at,
            "finished_at": timing.finished_at,
            "total_elapsed_seconds": round(timing.total_elapsed_seconds, 3),
            "total_elapsed": format_duration(timing.total_elapsed_seconds),
            "jobs": timing.jobs,
        },
    )
    verify_outputs([path], "timing write")
    return path


def job_transcript_dir(transcript: Transcript, transcripts_dir: Path) -> Path:
    """Per-section transcripts go under transcripts/sections; whole channels don't."""
    if transcript.part is not None:
        return transcripts_dir / "sections"
    return transcripts_dir


def combine_channel_transcripts(
    section_transcripts: Sequence[Transcript],
    transcripts_dir: Path,
    args: argparse.Namespace,
) -> tuple[list[Transcript], list[Path]]:
    """Recombine section transcripts into one transcript per channel.

    Sections were already written individually and their timestamps offset onto
    the session timeline. Channels that were not split pass through untouched.
    """
    groups: dict[str, list[Transcript]] = {}
    order: list[str] = []
    for transcript in section_transcripts:
        key = transcript.channel_stem or transcript.source.stem
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(transcript)

    channel_transcripts: list[Transcript] = []
    written: list[Path] = []
    for key in order:
        members = sorted(groups[key], key=lambda t: (t.part if t.part is not None else 0))
        if len(members) == 1 and members[0].part is None:
            channel_transcripts.append(members[0])  # already written as a whole channel
            continue

        segments: list[dict[str, Any]] = []
        for member in members:
            segments.extend(member.segments)
        segments.sort(key=lambda seg: float(seg["start"]))
        combined = Transcript(
            source=Path(key),
            channel=members[0].channel,
            label=members[0].label,
            segments=segments,
            metadata={
                "sections": len(members),
                "section_sources": [member.source.name for member in members],
            },
            channel_stem=key,
        )
        written.extend(write_transcript_outputs(combined, transcripts_dir, args))
        LOG.info("recombined %d sections into channel transcript %s", len(members), key)
        channel_transcripts.append(combined)
    return channel_transcripts, written


def planned_output_paths(
    work_dir: Path,
    jobs: Sequence[AudioJob],
    session_name: str,
    args: argparse.Namespace,
) -> list[Path]:
    transcripts_dir = work_dir / "transcripts"
    sections_dir = transcripts_dir / "sections"
    paths: list[Path] = []
    channel_stems: list[str] = []
    for job in jobs:
        if job.part is not None:
            paths.extend(transcript_paths(sections_dir, job.path.stem))
            stem = job.channel_stem or job.path.stem
            if stem not in channel_stems:
                channel_stems.append(stem)
        else:
            paths.extend(transcript_paths(transcripts_dir, job.path.stem))
    for stem in channel_stems:
        paths.extend(transcript_paths(transcripts_dir, stem))
    if args.merge:
        merged_dir = work_dir / "merged"
        paths.extend(merged_paths(merged_dir, session_name))
        paths.append(postprocessed_merged_txt_path(merged_dir, session_name))
    paths.append(timing_path(work_dir))
    return paths


def transcribe_one_job(
    index: int,
    total_jobs: int,
    job: AudioJob,
    engine: Any,
    args: argparse.Namespace,
    model: str,
) -> tuple[int, Transcript, dict[str, Any]]:
    job_started_at = now_iso()
    job_start = time.monotonic()
    part_note = f" part {job.part:02d}" if job.part is not None else ""
    LOG.info(
        "transcribing %s as %s%s (%d/%d) with %s",
        job.path.name,
        job.label,
        part_note,
        index,
        total_jobs,
        model,
    )
    try:
        segments, metadata = engine.transcribe(job.path)
    except PipelineError:
        raise
    except Exception as exc:
        raise PipelineError(f"STT failed for {job.path.name}: {exc}") from exc

    job_elapsed = time.monotonic() - job_start
    if not segments and not args.allow_empty:
        raise PipelineError(
            f"{job.path.name} produced no transcript segments; pass --allow-empty to keep empty outputs"
        )

    # Shift section timestamps back onto the full-session timeline.
    if job.offset_seconds:
        offset = float(job.offset_seconds)
        for segment in segments:
            if segment.get("start") is not None:
                segment["start"] = float(segment["start"]) + offset
            if segment.get("end") is not None:
                segment["end"] = float(segment["end"]) + offset
        metadata["offset_seconds"] = offset

    metadata["elapsed_seconds"] = round(job_elapsed, 3)
    if job.part is not None:
        metadata["part"] = job.part
    transcript = Transcript(
        source=job.path,
        channel=job.channel,
        label=job.label,
        segments=segments,
        metadata=metadata,
        part=job.part,
        channel_stem=job.channel_stem,
    )
    timing = {
        "source": job.path.name,
        "source_path": str(job.path),
        "channel": job.channel,
        "speaker": job.label,
        "part": job.part,
        "offset_seconds": round(float(job.offset_seconds), 3),
        "started_at": job_started_at,
        "finished_at": now_iso(),
        "elapsed_seconds": round(job_elapsed, 3),
        "elapsed": format_duration(job_elapsed),
        "segments": len(segments),
    }
    return index, transcript, timing


def transcribe_jobs(
    jobs: Sequence[AudioJob],
    engine: Any,
    args: argparse.Namespace,
    *,
    session_name: str,
    transcripts_dir: Path,
) -> tuple[list[Transcript], RunTiming, list[Path]]:
    transcripts: list[Transcript] = []
    timing_jobs: list[dict[str, Any]] = []
    written: list[Path] = []
    run_start = time.monotonic()
    started_at = now_iso()
    model = resolved_model_name(args, engine)
    total_jobs = len(jobs)
    parallel_jobs = min(args.parallel_jobs, total_jobs)

    if parallel_jobs > 1:
        LOG.info("running %d channel transcriptions concurrently", parallel_jobs)
        completed_rows: list[tuple[int, Transcript | None, dict[str, Any]]] = []
        with ThreadPoolExecutor(max_workers=parallel_jobs) as executor:
            futures = [
                executor.submit(transcribe_one_job, index, total_jobs, job, engine, args, model)
                for index, job in enumerate(jobs, 1)
            ]
            for future in as_completed(futures):
                index, transcript, timing = future.result()
                target_dir = job_transcript_dir(transcript, transcripts_dir)
                written.extend(write_transcript_outputs(transcript, target_dir, args))
                LOG.info("wrote transcript outputs for %s", transcript.source.name)
                completed_rows.append((index, transcript, timing))
                total_elapsed = time.monotonic() - run_start
                completed = len(completed_rows)
                remaining_jobs = total_jobs - completed
                average_elapsed = total_elapsed / completed
                estimated_remaining = average_elapsed * remaining_jobs
                LOG.info(
                    "completed %s in %s; elapsed %s; estimated remaining %s; ETA %s",
                    transcript.source.name,
                    timing["elapsed"],
                    format_duration(total_elapsed),
                    format_duration(estimated_remaining),
                    eta_text(estimated_remaining),
                )
        completed_rows.sort(key=lambda row: row[0])
        transcripts = [row[1] for row in completed_rows if row[1] is not None]
        timing_jobs = [row[2] for row in completed_rows]
    else:
        for index, job in enumerate(jobs, 1):
            _, transcript, timing = transcribe_one_job(index, total_jobs, job, engine, args, model)
            target_dir = job_transcript_dir(transcript, transcripts_dir)
            written.extend(write_transcript_outputs(transcript, target_dir, args))
            LOG.info("wrote transcript outputs for %s", transcript.source.name)
            transcripts.append(transcript)
            timing_jobs.append(timing)

            total_elapsed = time.monotonic() - run_start
            completed = len(timing_jobs)
            remaining_jobs = total_jobs - completed
            average_elapsed = total_elapsed / completed
            estimated_remaining = average_elapsed * remaining_jobs
            LOG.info(
                "completed %s in %s; elapsed %s; estimated remaining %s; ETA %s",
                transcript.source.name,
                timing["elapsed"],
                format_duration(total_elapsed),
                format_duration(estimated_remaining),
                eta_text(estimated_remaining),
            )

    total_elapsed = time.monotonic() - run_start
    return (
        transcripts,
        RunTiming(
            session=session_name,
            engine=args.engine,
            model=model,
            started_at=started_at,
            finished_at=now_iso(),
            total_elapsed_seconds=total_elapsed,
            jobs=timing_jobs,
        ),
        written,
    )


def validate_args(args: argparse.Namespace) -> None:
    if args.mode == "stereo" and not args.allow_downmix:
        raise PipelineError("--mode stereo downmixes audio; pass --allow-downmix to make that explicit")
    if args.audio_only and args.cleanup:
        raise PipelineError("--cleanup only applies when this script runs TRM conversion")
    if args.threads is not None and args.threads <= 0:
        raise PipelineError("--threads must be a positive integer")
    if args.parallel_jobs <= 0:
        raise PipelineError("--parallel-jobs must be a positive integer")
    if getattr(args, "section_minutes", 0) is not None and args.section_minutes < 0:
        raise PipelineError("--section-minutes must be zero or greater")
    if args.parallel_jobs > 1 and args.engine != "whisper.cpp":
        raise PipelineError("--parallel-jobs > 1 is currently supported only with --engine whisper.cpp")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Convert FTR/TRM recordings to split-channel audio and run local speech-to-text."
        )
    )
    parser.add_argument("input", help="TRM/FTR file or directory, or prepared audio path with --audio-only")
    parser.add_argument(
        "--work-dir",
        help="working/output directory (default: INPUT/stt for directories)",
    )
    parser.add_argument(
        "--audio-only",
        action="store_true",
        help="skip TRM conversion and transcribe existing audio files from INPUT",
    )
    parser.add_argument(
        "--format",
        choices=["flac", "wav"],
        default="flac",
        help="prepared audio format when converting TRM chunks (default: flac)",
    )
    parser.add_argument(
        "--mode",
        choices=["split", "stereo"],
        default="split",
        help="audio preparation mode for TRM conversion (default: split)",
    )
    parser.add_argument(
        "--allow-downmix",
        action="store_true",
        help="required when using --mode stereo",
    )
    parser.add_argument(
        "--engine",
        choices=["faster-whisper", "whisper.cpp"],
        default="faster-whisper",
        help="local STT engine to use (default: faster-whisper)",
    )
    parser.add_argument(
        "--model",
        default="default",
        help=(
            "faster-whisper model name/path, or whisper.cpp ggml model path; "
            "default means large-v3 for faster-whisper or the bundled ggml model for whisper.cpp"
        ),
    )
    parser.add_argument(
        "--language",
        default="en",
        help="language code, or auto to detect (default: en)",
    )
    parser.add_argument(
        "--device",
        default="auto",
        help="faster-whisper device (default: auto)",
    )
    parser.add_argument(
        "--compute-type",
        default="default",
        help="faster-whisper compute type (default: default)",
    )
    parser.add_argument(
        "--vad-filter",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="enable faster-whisper VAD filtering (default: enabled)",
    )
    parser.add_argument(
        "--beam-size",
        type=int,
        default=5,
        help="beam size for faster-whisper (default: 5)",
    )
    parser.add_argument(
        "--word-timestamps",
        action="store_true",
        help="include word timestamp data when supported by the engine",
    )
    parser.add_argument(
        "--threads",
        type=int,
        help="number of whisper.cpp threads to use; omit for whisper.cpp default",
    )
    parser.add_argument(
        "--parallel-jobs",
        type=int,
        default=1,
        help="number of channel files to transcribe concurrently with whisper.cpp (default: 1)",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help="write timestamp-sorted merged transcript with channel labels",
    )
    parser.add_argument(
        "--allow-empty",
        action="store_true",
        help="allow a channel to produce zero transcript segments",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="replace existing audio/transcript outputs",
    )
    parser.add_argument(
        "--cleanup",
        action="store_true",
        help="remove converter intermediate audio after joined audio is written",
    )
    parser.add_argument(
        "--session-name",
        help="base session name for joined audio and merged transcripts",
    )
    parser.add_argument(
        "--section-minutes",
        type=float,
        default=DEFAULT_SECTION_MINUTES,
        help=(
            "split any channel longer than this many minutes into sections of at "
            "most this length before transcription (0 disables; default: "
            f"{DEFAULT_SECTION_MINUTES})"
        ),
    )
    parser.add_argument(
        "--converter",
        help="path to ftr_trm_converter.py (default: sibling script)",
    )
    parser.add_argument(
        "--decoder",
        choices=["auto", "native", "aac", "ftr"],
        default="auto",
        help="TRM decoder strategy passed to ftr_trm_converter.py (default: auto)",
    )
    parser.add_argument(
        "--ffmpeg",
        help="ffmpeg executable/path for TRM conversion; defaults to PATH or known static build",
    )
    parser.add_argument(
        "--ffprobe",
        help="ffprobe executable/path for TRM conversion; defaults to PATH or known static build",
    )
    parser.add_argument(
        "--whisper-cpp-bin",
        default="whisper-cli",
        help="whisper.cpp CLI binary when --engine whisper.cpp (default: whisper-cli)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="enable debug logging",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    try:
        validate_args(args)
        input_path = Path(args.input)
        work_dir = Path(args.work_dir) if args.work_dir else default_work_dir(input_path, args.audio_only)
        work_dir.mkdir(parents=True, exist_ok=True)

        jobs = prepare_audio(args, input_path, work_dir)
        session_name = args.session_name or infer_session_name(input_path, jobs)
        LOG.info("session: %s", session_name)
        LOG.info("audio jobs: %s", ", ".join(job.path.name for job in jobs))

        transcripts_dir = work_dir / "transcripts"
        ensure_can_write(planned_output_paths(work_dir, jobs, session_name, args), args.overwrite)

        engine = make_engine(args, work_dir)
        section_transcripts, timing, written = transcribe_jobs(
            jobs,
            engine,
            args,
            session_name=session_name,
            transcripts_dir=transcripts_dir,
        )

        channel_transcripts, channel_written = combine_channel_transcripts(
            section_transcripts, transcripts_dir, args
        )
        written.extend(channel_written)

        if args.merge:
            written.extend(
                write_merged_outputs(channel_transcripts, work_dir / "merged", session_name, args)
            )

        written.append(write_timing_output(work_dir, timing, args))

        LOG.info("transcription complete in %s", format_duration(timing.total_elapsed_seconds))
        for path in written:
            LOG.info("  output: %s", path)
        return 0
    except PipelineError as exc:
        LOG.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        LOG.error("interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
