#!/usr/bin/env python3
"""Run the TRM transcription pipeline across multiple whisper.cpp models."""

from __future__ import annotations

import argparse
import csv
import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Sequence


DEFAULT_MODELS = [
    "models/ggml-base.en.bin",
    "models/ggml-small.en.bin",
    "models/ggml-medium.en.bin",
    "models/ggml-large-v3.bin",
]


def safe_model_name(path: Path) -> str:
    name = path.stem
    if name.startswith("ggml-"):
        name = name[5:]
    return name


def run_command(args: Sequence[str | Path]) -> None:
    print(shlex.join(str(part) for part in args), flush=True)
    completed = subprocess.run([str(part) for part in args], check=False)
    if completed.returncode != 0:
        raise SystemExit(completed.returncode)


def read_timing(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path: Path, payload: object) -> None:
    with path.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")


def write_csv(path: Path, rows: list[dict]) -> None:
    fieldnames = [
        "model",
        "work_dir",
        "total_elapsed_seconds",
        "total_elapsed",
        "segments",
        "channel_1_seconds",
        "channel_2_seconds",
        "channel_3_seconds",
        "channel_4_seconds",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def summarize_timing(model: Path, work_dir: Path, timing: dict) -> dict:
    row = {
        "model": str(model),
        "work_dir": str(work_dir),
        "total_elapsed_seconds": timing["total_elapsed_seconds"],
        "total_elapsed": timing["total_elapsed"],
        "segments": sum(job.get("segments", 0) for job in timing.get("jobs", [])),
        "channel_1_seconds": "",
        "channel_2_seconds": "",
        "channel_3_seconds": "",
        "channel_4_seconds": "",
    }
    for job in timing.get("jobs", []):
        channel = job.get("channel")
        if channel in {1, 2, 3, 4}:
            row[f"channel_{channel}_seconds"] = job.get("elapsed_seconds", "")
    return row


def existing_models(model_args: Sequence[str]) -> list[Path]:
    models: list[Path] = []
    for item in model_args:
        path = Path(item)
        if path.is_file():
            models.append(path)
        else:
            print(f"Skipping missing model: {path}", file=sys.stderr)
    if not models:
        raise SystemExit("No model files found.")
    return models


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Benchmark TRM transcription across whisper.cpp models.")
    parser.add_argument(
        "input",
        help="prepared audio directory, or TRM directory if --convert is passed",
    )
    parser.add_argument(
        "--work-root",
        default="trm/benchmarks",
        help="directory where per-model outputs and summary files are written",
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=DEFAULT_MODELS,
        help="model files to test",
    )
    parser.add_argument("--language", default="en")
    parser.add_argument("--threads", type=int)
    parser.add_argument(
        "--parallel-jobs",
        type=int,
        default=1,
        help="number of channel files to transcribe concurrently per model",
    )
    parser.add_argument(
        "--convert",
        action="store_true",
        help="treat input as TRM/FTR and run conversion for each model; default assumes prepared audio",
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--allow-empty", action="store_true")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    models = existing_models(args.models)
    work_root = Path(args.work_root)
    work_root.mkdir(parents=True, exist_ok=True)

    script = Path(__file__).resolve().with_name("ftr_trm_transcribe.py")
    rows: list[dict] = []
    for model in models:
        name = safe_model_name(model)
        work_dir = work_root / name
        cmd: list[str | Path] = [
            sys.executable,
            script,
            args.input,
            "--work-dir",
            work_dir,
            "--engine",
            "whisper.cpp",
            "--model",
            model,
            "--language",
            args.language,
            "--merge",
        ]
        if not args.convert:
            cmd.append("--audio-only")
        if args.threads:
            cmd.extend(["--threads", str(args.threads)])
        if args.parallel_jobs:
            cmd.extend(["--parallel-jobs", str(args.parallel_jobs)])
        if args.overwrite:
            cmd.append("--overwrite")
        if args.allow_empty:
            cmd.append("--allow-empty")

        run_command(cmd)
        timing = read_timing(work_dir / "timing.json")
        rows.append(summarize_timing(model, work_dir, timing))

    write_json(work_root / "benchmark_summary.json", rows)
    write_csv(work_root / "benchmark_summary.csv", rows)
    print(f"Wrote {work_root / 'benchmark_summary.csv'}")
    print(f"Wrote {work_root / 'benchmark_summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
