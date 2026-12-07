"""Per-run log file for the GUI (no Tk dependency, so it is unit-testable).

The window is launched via pythonw with no console, so the on-screen log is
otherwise the only record of a run. RunLog appends each run to
<output_dir>/run.log. If the file can't be opened (permissions, OneDrive
lock), it becomes a silent no-op so the run still proceeds.
"""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path
from typing import IO

LOG_NAME = "run.log"


class RunLog:
    def __init__(self, path: Path, fh: IO[str] | None, error: str | None = None) -> None:
        self.path = path
        self._fh = fh
        self.error = error

    @classmethod
    def open(cls, output_dir: Path, filename: str = LOG_NAME) -> "RunLog":
        path = Path(output_dir) / filename
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = open(path, "a", encoding="utf-8", errors="replace")
        except OSError as exc:
            return cls(path, None, str(exc))
        return cls(path, fh)

    @property
    def enabled(self) -> bool:
        return self._fh is not None

    def write_header(self, input_dir: Path, model: str, argv: list[str]) -> None:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.write(
            f"\n===== Run started {stamp} =====\n"
            f"Input folder: {input_dir}\n"
            f"Model: {model}\n"
            f"Command: {subprocess.list2cmdline(argv)}\n\n"
        )

    def write(self, text: str) -> None:
        if self._fh is None:
            return
        try:
            self._fh.write(text)
            self._fh.flush()
        except (OSError, ValueError):
            pass  # never let logging break a run

    def close(self) -> None:
        if self._fh is None:
            return
        try:
            self._fh.close()
        except OSError:
            pass
        self._fh = None
