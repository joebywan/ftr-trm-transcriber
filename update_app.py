#!/usr/bin/env python3
"""Update the transcriber in place from the latest GitHub release.

Used by the app itself (when the user accepts the "Update available"
prompt) and by update.bat (needs internet). It:
  1. asks GitHub for the latest release and compares it with version.py,
  2. downloads that release's source zip and checks it really is this app,
  3. copies the new program files over this folder, never touching the
     downloaded engine/models or local records (see PROTECTED),
  4. runs setup_deps.py so anything new the release needs gets downloaded.

If anything fails before step 3, nothing in this folder has been changed.
All network/IO steps are injectable so the logic is unit-tested offline.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

from update_check import REPO, Release, fetch_latest_release, is_newer

ROOT = Path(__file__).resolve().parent
APP_MARKER = "trm_stt_app.py"
# Top-level names in the install folder that an update must never overwrite:
# downloaded tools/models (setup_deps.py) and local records.
PROTECTED = frozenset({
    "bin", "models", "vendor", ".setup_downloads", ".setup_complete.json",
    "usage_state.json", "trm_app.log",
})


def archive_url(tag: str, repo: str = REPO) -> str:
    return f"https://github.com/{repo}/archive/refs/tags/{tag}.zip"


def find_source_root(extract_dir: Path) -> Optional[Path]:
    """The top folder of an extracted GitHub source zip, if it is this app."""
    for child in sorted(Path(extract_dir).iterdir()):
        if child.is_dir() and (child / APP_MARKER).is_file():
            return child
    return None


def install_files(src: Path, dst: Path) -> list[str]:
    """Copy every file under `src` into `dst`, skipping PROTECTED names.
    Returns the relative paths copied."""
    copied: list[str] = []
    for path in sorted(Path(src).rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src)
        if rel.parts[0] in PROTECTED:
            continue
        target = Path(dst) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(rel.as_posix())
    return copied


def restart_command(root: Path, python: str) -> list[str]:
    """The command that starts the (updated) app again."""
    return [python, str(Path(root) / APP_MARKER)]


def run_streaming(
    argv: list[str], cwd: Path, on_line: Callable[[str], None], **popen_kwargs
) -> int:
    """Run a command, passing each output line to `on_line`; return its exit
    code (1 if it could not be started)."""
    try:
        proc = subprocess.Popen(
            argv, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, text=True, errors="replace", bufsize=1,
            **popen_kwargs,
        )
    except OSError as exc:
        on_line(f"Could not start {argv[0]}: {exc}\n")
        return 1
    with proc:  # closes the output pipe when done
        assert proc.stdout is not None
        for line in proc.stdout:
            on_line(line)
        return proc.wait()


def _download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "ftr-trm-transcriber-updater"})
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:  # noqa: S310
        shutil.copyfileobj(resp, fh)


def _run_setup(root: Path) -> int:
    return subprocess.call([sys.executable, str(Path(root) / "setup_deps.py")], cwd=str(root))


def _confirm() -> bool:
    try:
        answer = input("Install it now? Close the transcriber window first. [Y/n] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("", "y", "yes")


def run_update(
    root: Path,
    current_version: str,
    *,
    lookup: Callable[[], Optional[Release]] = fetch_latest_release,
    download: Callable[[str, Path], None] = _download,
    confirm: Callable[[], bool] = _confirm,
    run_setup: Callable[[Path], int] = _run_setup,
    log: Callable[[str], None] = print,
) -> int:
    """Returns 0 when up to date, updated or cancelled; 1 on failure."""
    log(f"Installed version: {current_version}")
    log("Checking GitHub for a newer version...")
    release = lookup()
    if release is None:
        log("Could not check for updates. Check the internet connection and try again.")
        return 1
    if not is_newer(release.version, current_version):
        log(f"You already have the latest version ({current_version}). Nothing to do.")
        return 0

    log(f"New version available: {release.version}")
    if not confirm():
        log("Update cancelled. Nothing was changed.")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "release.zip"
        try:
            log("Downloading...")
            download(archive_url(release.tag), zip_path)
            extract_dir = Path(tmp) / "extracted"
            with zipfile.ZipFile(zip_path) as zf:
                zf.extractall(extract_dir)
        except Exception as exc:
            log(f"Download failed ({exc}). Nothing was changed.")
            return 1
        source = find_source_root(extract_dir)
        if source is None:
            log("The download did not look like this app. Nothing was changed.")
            return 1
        copied = install_files(source, root)

    log(f"Updated {len(copied)} program files to version {release.version}.")
    log("Running setup to fetch anything the new version needs...")
    if run_setup(Path(root)) != 0:
        log("Setup reported a problem. Run setup.bat again once online.")
        return 1
    log(f"Update complete. You are now on version {release.version}.")
    return 0


def main() -> int:
    from version import APP_VERSION

    code = run_update(ROOT, APP_VERSION)
    if code == 0:
        print("Double-click run.bat to start the transcriber.")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
