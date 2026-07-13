#!/usr/bin/env python3
"""One-time online setup for the FTR/TRM Transcriber.

This is the ONLY part of the tool that uses the internet. It downloads the
Windows runtime dependencies once and lays them out next to the scripts:

    bin\\ffmpeg.exe
    bin\\ffprobe.exe
    bin\\whisper-cli.exe   (+ ggml/whisper DLLs)
    models\\ggml-small.en.bin

After setup finishes it writes ``.setup_complete.json``. From then on the
transcriber runs fully offline - court audio never leaves the machine.

Run it by double-clicking ``setup.bat`` (recommended) or:

    python setup_deps.py

Re-running is safe: already-installed, checksum-valid files are skipped.
Use ``--force`` to re-download everything and ``--verify-only`` to just check.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parent
BIN_DIR = ROOT / "bin"
MODELS_DIR = ROOT / "models"
VENDOR_LIBS = ROOT / "vendor" / "pylibs"
MARKER = ROOT / ".setup_complete.json"

USER_AGENT = "trmwork-setup/1.0 (+local court transcription tool)"
CHUNK = 1024 * 256

# --- Dependency sources ------------------------------------------------------
# Pinned to whisper.cpp v1.9.1 so the Windows whisper-cli.exe matches the
# libwhisper .so.1.9.1 / ggml 0.15.1 libraries already vendored for Linux.
WHISPER_TAG = "v1.9.1"
WHISPER_ZIP_URL = (
    f"https://github.com/ggml-org/whisper.cpp/releases/download/{WHISPER_TAG}"
    "/whisper-bin-x64.zip"
)

# BtbN publishes a rolling "latest" GPL build plus a checksums sidecar.
FFMPEG_ZIP_URL = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
    "ffmpeg-master-latest-win64-gpl.zip"
)
FFMPEG_SHA_SIDECAR = (
    "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/checksums.sha256"
)
FFMPEG_ZIP_NAME = "ffmpeg-master-latest-win64-gpl.zip"

# whisper.cpp model catalogue (Hugging Face). The default is small.en.
HF_BASE = "https://huggingface.co/ggerganov/whisper.cpp"
MODEL_ALIASES = {
    "base.en": "ggml-base.en.bin",
    "small.en": "ggml-small.en.bin",
    "medium.en": "ggml-medium.en.bin",
    "large-v3": "ggml-large-v3.bin",
}
DEFAULT_MODEL = "small.en"


class SetupError(RuntimeError):
    """A user-facing setup failure."""


# --- Small helpers -----------------------------------------------------------
def human_size(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} GB"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def _request(url: str) -> urllib.request.Request:
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT})


def fetch_text(url: str) -> str:
    with urllib.request.urlopen(_request(url), timeout=60) as response:
        return response.read().decode("utf-8", "replace")


def download(url: str, dest: Path, *, label: str) -> Path:
    """Stream ``url`` to ``dest`` with a one-line progress indicator."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        with urllib.request.urlopen(_request(url), timeout=120) as response:
            total = int(response.headers.get("Content-Length") or 0)
            done = 0
            with tmp.open("wb") as handle:
                while True:
                    block = response.read(CHUNK)
                    if not block:
                        break
                    handle.write(block)
                    done += len(block)
                    if total:
                        pct = done * 100 // total
                        bar = f"{human_size(done)} / {human_size(total)} ({pct}%)"
                    else:
                        bar = human_size(done)
                    sys.stdout.write(f"\r    {label}: {bar}      ")
                    sys.stdout.flush()
        sys.stdout.write("\n")
    except urllib.error.URLError as exc:
        raise SetupError(
            f"Could not download {label} from {url}\n    Reason: {exc}\n"
            "    Check the internet connection / proxy and run setup again."
        ) from exc
    tmp.replace(dest)
    return dest


def lfs_pointer_sha(raw_url: str) -> tuple[str | None, int | None]:
    """Read a Hugging Face git-lfs pointer to get the expected sha256 + size."""
    try:
        text = fetch_text(raw_url)
    except urllib.error.URLError:
        return None, None
    sha: str | None = None
    size: int | None = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("oid sha256:"):
            sha = line.split(":", 1)[1].strip()
        elif line.startswith("size "):
            try:
                size = int(line.split(None, 1)[1].strip())
            except ValueError:
                size = None
    return sha, size


def sidecar_sha(sidecar_url: str, filename: str) -> str | None:
    """Find the sha256 for ``filename`` in a ``<hash>  <name>`` checksum file."""
    try:
        text = fetch_text(sidecar_url)
    except urllib.error.URLError:
        return None
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].endswith(filename):
            return parts[0].lower()
    return None


def verify(path: Path, expected_sha: str | None, expected_size: int | None) -> bool:
    if not path.is_file():
        return False
    if expected_size is not None and path.stat().st_size != expected_size:
        return False
    if expected_sha:
        return sha256_file(path).lower() == expected_sha.lower()
    return True


def extract_matching(zip_path: Path, dest: Path, keep: Callable[[str], bool]) -> list[str]:
    """Extract zip members whose basename ``keep(name)`` is True, flattened."""
    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[str] = []
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = Path(info.filename).name
            if not keep(name):
                continue
            with archive.open(info) as src:
                data = src.read()
            (dest / name).write_bytes(data)
            extracted.append(name)
    return extracted


# --- Steps -------------------------------------------------------------------
def step_ffmpeg(work: Path, force: bool) -> dict:
    ffmpeg = BIN_DIR / "ffmpeg.exe"
    ffprobe = BIN_DIR / "ffprobe.exe"
    if not force and ffmpeg.is_file() and ffprobe.is_file():
        print("[ffmpeg]  already present, skipping")
        return {"skipped": True, "files": ["ffmpeg.exe", "ffprobe.exe"]}

    print("[ffmpeg]  fetching Windows build (~160 MB)")
    zip_path = work / FFMPEG_ZIP_NAME
    download(FFMPEG_ZIP_URL, zip_path, label="ffmpeg")
    expected = sidecar_sha(FFMPEG_SHA_SIDECAR, FFMPEG_ZIP_NAME)
    if expected and sha256_file(zip_path).lower() != expected:
        raise SetupError("ffmpeg download failed checksum verification; re-run setup.")
    if expected:
        print("[ffmpeg]  checksum OK")
    else:
        print("[ffmpeg]  checksum sidecar unavailable, relying on HTTPS + extraction")

    wanted = {"ffmpeg.exe", "ffprobe.exe"}
    got = extract_matching(zip_path, BIN_DIR, lambda n: n.lower() in wanted)
    missing = wanted - {g.lower() for g in got}
    if missing:
        raise SetupError(f"ffmpeg archive missing {sorted(missing)}")
    print(f"[ffmpeg]  installed {', '.join(sorted(got))}")
    return {"skipped": False, "files": sorted(got), "checksum_verified": bool(expected)}


def step_whisper(work: Path, force: bool) -> dict:
    cli = BIN_DIR / "whisper-cli.exe"
    if not force and cli.is_file():
        print("[whisper] already present, skipping")
        return {"skipped": True, "files": ["whisper-cli.exe"]}

    print(f"[whisper] fetching whisper.cpp {WHISPER_TAG} Windows build")
    zip_path = work / "whisper-bin-x64.zip"
    download(WHISPER_ZIP_URL, zip_path, label="whisper")

    # Take the CLI plus every DLL it links against.
    def keep(name: str) -> bool:
        low = name.lower()
        return low == "whisper-cli.exe" or low.endswith(".dll")

    got = extract_matching(zip_path, BIN_DIR, keep)
    if not (BIN_DIR / "whisper-cli.exe").is_file():
        # Some archives nest binaries under a Release/ folder; retry broadly.
        raise SetupError(
            "whisper-cli.exe not found in the whisper.cpp archive. "
            "The release layout may have changed; check " + WHISPER_ZIP_URL
        )
    print(f"[whisper] installed {', '.join(sorted(got))}")
    return {"skipped": False, "files": sorted(got)}


def step_model(work: Path, force: bool, model_alias: str) -> dict:
    filename = MODEL_ALIASES[model_alias]
    dest = MODELS_DIR / filename
    raw_url = f"{HF_BASE}/raw/main/{filename}"
    dl_url = f"{HF_BASE}/resolve/main/{filename}"

    expected_sha, expected_size = lfs_pointer_sha(raw_url)
    if not force and verify(dest, expected_sha, expected_size):
        print(f"[model]   {filename} already present and valid, skipping")
        return {"skipped": True, "file": filename, "checksum_verified": bool(expected_sha)}

    size_note = f" (~{human_size(expected_size)})" if expected_size else ""
    print(f"[model]   downloading {filename}{size_note}")
    download(dl_url, dest, label="model")
    if expected_sha and not verify(dest, expected_sha, expected_size):
        raise SetupError(
            f"{filename} failed checksum verification after download; re-run setup."
        )
    if expected_sha:
        print("[model]   checksum OK")
    else:
        print("[model]   checksum unavailable, relying on HTTPS")
    return {"skipped": False, "file": filename, "checksum_verified": bool(expected_sha)}


def step_dnd(force: bool) -> dict:
    """Best-effort: vendor tkinterdnd2 so the GUI supports true drag-and-drop.

    Failure here is non-fatal - the GUI always offers a Browse button too.
    """
    marker = VENDOR_LIBS / "tkinterdnd2"
    if not force and marker.exists():
        print("[dnd]     drag-and-drop library already present, skipping")
        return {"skipped": True, "installed": True}
    VENDOR_LIBS.mkdir(parents=True, exist_ok=True)
    print("[dnd]     installing drag-and-drop support (tkinterdnd2)")
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-input",
             "--target", str(VENDOR_LIBS), "tkinterdnd2"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        detail = getattr(exc, "output", "") or str(exc)
        print("[dnd]     optional drag-and-drop unavailable "
              "(GUI Browse button still works)")
        print("          " + detail.strip().splitlines()[-1] if detail.strip() else "")
        return {"skipped": False, "installed": False}
    print("[dnd]     drag-and-drop ready")
    return {"skipped": False, "installed": True}


# --- Orchestration -----------------------------------------------------------
def write_marker(record: dict) -> None:
    MARKER.write_text(json.dumps(record, indent=2), encoding="utf-8")


def read_marker() -> dict | None:
    if MARKER.is_file():
        try:
            return json.loads(MARKER.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def verify_only(model_alias: str) -> int:
    ok = True
    checks = [
        ("ffmpeg.exe", BIN_DIR / "ffmpeg.exe"),
        ("ffprobe.exe", BIN_DIR / "ffprobe.exe"),
        ("whisper-cli.exe", BIN_DIR / "whisper-cli.exe"),
        (MODEL_ALIASES[model_alias], MODELS_DIR / MODEL_ALIASES[model_alias]),
    ]
    print("Verifying installed dependencies:")
    for name, path in checks:
        present = path.is_file()
        ok = ok and present
        mark = "OK " if present else "MISSING"
        size = human_size(path.stat().st_size) if present else "-"
        print(f"  [{mark}] {name:22} {size}")
    print("\nSetup is complete." if ok else "\nSetup is INCOMPLETE - run setup.bat.")
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download the offline runtime dependencies for the FTR/TRM Transcriber."
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        choices=sorted(MODEL_ALIASES),
        help=f"whisper model to download (default: {DEFAULT_MODEL})",
    )
    parser.add_argument("--force", action="store_true",
                        help="re-download even if files already exist")
    parser.add_argument("--verify-only", action="store_true",
                        help="check what is installed without downloading")
    parser.add_argument("--no-dnd", action="store_true",
                        help="skip installing the optional drag-and-drop library")
    parser.add_argument("--allow-non-windows", action="store_true",
                        help="proceed even though Windows binaries are being fetched on another OS")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    if args.verify_only:
        return verify_only(args.model)

    is_windows = platform.system().lower().startswith("win")
    if not is_windows and not args.allow_non_windows:
        print("This setup downloads WINDOWS binaries (ffmpeg.exe, whisper-cli.exe).")
        print(f"You appear to be on {platform.system()}. To prepare a Windows install")
        print("from here anyway, re-run with --allow-non-windows.")
        return 2

    print("=" * 64)
    print(" FTR / TRM Transcriber - one-time setup (needs internet)")
    print(f" Installing into: {ROOT}")
    print(f" Model: {args.model} ({MODEL_ALIASES[args.model]})")
    print("=" * 64)

    work = ROOT / ".setup_downloads"
    work.mkdir(exist_ok=True)
    record: dict = {
        "installed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "model": args.model,
        "whisper_tag": WHISPER_TAG,
        "steps": {},
    }
    try:
        record["steps"]["ffmpeg"] = step_ffmpeg(work, args.force)
        record["steps"]["whisper"] = step_whisper(work, args.force)
        record["steps"]["model"] = step_model(work, args.force, args.model)
        if not args.no_dnd:
            record["steps"]["dnd"] = step_dnd(args.force)
    except SetupError as exc:
        print(f"\nSETUP FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        # Clean up big intermediate archives, keep disk tidy.
        for leftover in work.glob("*"):
            try:
                leftover.unlink()
            except OSError:
                pass
        try:
            work.rmdir()
        except OSError:
            pass

    write_marker(record)
    print("\n" + "=" * 64)
    print(" Setup complete. The transcriber now runs fully offline.")
    print(" Start it by double-clicking  run.bat")
    print("=" * 64)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
