#!/usr/bin/env python3
"""One-step TRM conversion and speech-to-text wrapper.

This is the simple entry point for supplied TRM folders. It delegates the
actual conversion and transcription work to ftr_trm_transcribe.py.
"""

from __future__ import annotations

import argparse
import shlex
from pathlib import Path
from typing import Sequence

import ftr_trm_transcribe


SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_MODEL = "small.en"
MODEL_ALIASES = {
    "base": "ggml-base.en.bin",
    "base.en": "ggml-base.en.bin",
    "small": "ggml-small.en.bin",
    "small.en": "ggml-small.en.bin",
    "medium": "ggml-medium.en.bin",
    "medium.en": "ggml-medium.en.bin",
    "large": "ggml-large-v3.bin",
    "large-v3": "ggml-large-v3.bin",
}


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return parsed


def default_output_dir(input_path: Path) -> Path:
    if input_path.is_dir():
        return input_path / "stt"
    return input_path.parent / f"{input_path.stem}_stt"


def existing_model_candidates(value: str) -> list[Path]:
    path = Path(value).expanduser()
    candidates = [path]
    if not path.is_absolute():
        candidates.extend(
            [
                SCRIPT_DIR / value,
                SCRIPT_DIR / "models" / value,
                SCRIPT_DIR / "models" / f"ggml-{value}.bin",
                SCRIPT_DIR / "models" / f"ggml-{value}.en.bin",
            ]
        )
    return candidates


def resolve_model(value: str) -> str:
    normalized = value.strip().lower()
    if normalized in {"", "default"}:
        normalized = DEFAULT_MODEL

    alias = MODEL_ALIASES.get(normalized)
    if alias:
        candidate = SCRIPT_DIR / "models" / alias
        if candidate.is_file():
            return str(candidate)
        raise argparse.ArgumentTypeError(f"model alias {value!r} was not found at {candidate}")

    for candidate in existing_model_candidates(value.strip()):
        if candidate.is_file():
            return str(candidate)

    known = ", ".join(sorted(MODEL_ALIASES))
    raise argparse.ArgumentTypeError(
        f"model must be a local .bin file or one of these aliases: {known}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert supplied TRM/FTR recordings and transcribe them in one step."
    )
    parser.add_argument("input", help="TRM/FTR file or directory")
    parser.add_argument(
        "-o",
        "--output-dir",
        help="output directory (default: INPUT/stt for directories)",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=(
            "whisper.cpp model alias or .bin path "
            f"(default: {DEFAULT_MODEL}; aliases: base.en, small.en, medium.en, large-v3)"
        ),
    )
    parser.add_argument(
        "--language",
        default="en",
        help="language code, or auto to detect (default: en)",
    )
    parser.add_argument(
        "--parallel-jobs",
        type=positive_int,
        default=4,
        help="number of channel files to transcribe concurrently (default: 4)",
    )
    parser.add_argument(
        "--threads",
        type=positive_int,
        default=6,
        help="threads per whisper.cpp process (default: 6)",
    )
    parser.add_argument(
        "--session-name",
        help="base name for joined audio and merged transcript outputs",
    )
    parser.add_argument(
        "--format",
        choices=["flac", "wav"],
        default="flac",
        help="converted split-channel audio format (default: flac)",
    )
    parser.add_argument(
        "--decoder",
        choices=["auto", "native", "aac", "ftr"],
        default="auto",
        help="TRM decoder strategy passed to the converter (default: auto)",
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
        "--allow-empty",
        action="store_true",
        help="allow a channel to produce zero transcript segments",
    )
    parser.add_argument(
        "--ffmpeg",
        help="ffmpeg executable/path for TRM conversion",
    )
    parser.add_argument(
        "--ffprobe",
        help="ffprobe executable/path for TRM conversion",
    )
    parser.add_argument(
        "--whisper-cpp-bin",
        default="whisper-cli",
        help="whisper.cpp CLI binary (default: whisper-cli)",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="enable debug logging",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the underlying ftr_trm_transcribe.py arguments without running",
    )
    return parser


def transcribe_args(args: argparse.Namespace) -> list[str]:
    input_path = Path(args.input)
    output_dir = Path(args.output_dir) if args.output_dir else default_output_dir(input_path)

    argv = [
        str(input_path),
        "--work-dir",
        str(output_dir),
        "--engine",
        "whisper.cpp",
        "--model",
        args.model,
        "--language",
        args.language,
        "--format",
        args.format,
        "--mode",
        "split",
        "--parallel-jobs",
        str(args.parallel_jobs),
        "--threads",
        str(args.threads),
        "--merge",
        "--decoder",
        args.decoder,
        "--whisper-cpp-bin",
        args.whisper_cpp_bin,
    ]
    if args.session_name:
        argv.extend(["--session-name", args.session_name])
    if args.overwrite:
        argv.append("--overwrite")
    if args.cleanup:
        argv.append("--cleanup")
    if args.allow_empty:
        argv.append("--allow-empty")
    if args.ffmpeg:
        argv.extend(["--ffmpeg", args.ffmpeg])
    if args.ffprobe:
        argv.extend(["--ffprobe", args.ffprobe])
    if args.verbose:
        argv.append("--verbose")
    return argv


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.model = resolve_model(args.model)
    except argparse.ArgumentTypeError as exc:
        parser.error(str(exc))
    delegated_args = transcribe_args(args)

    if args.dry_run:
        print("python3 ftr_trm_transcribe.py " + shlex.join(delegated_args))
        return 0

    return ftr_trm_transcribe.main(delegated_args)


if __name__ == "__main__":
    raise SystemExit(main())
