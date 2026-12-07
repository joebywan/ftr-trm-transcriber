"""Tests for isolating external-tool subprocesses from console control events."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import ftr_trm_converter  # noqa: E402
import ftr_trm_transcribe  # noqa: E402

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
STATUS_CONTROL_C_EXIT_CODES = (3221225786, -1073741510)


def completed(returncode: int, stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["ffmpeg"], returncode=returncode, stdout="", stderr=stderr)


class IsolatedKwargsTests(unittest.TestCase):
    def test_windows_gets_new_hidden_console_and_process_group(self) -> None:
        with mock.patch.object(ftr_trm_converter.os, "name", "nt"):
            kwargs = ftr_trm_transcribe.isolated_subprocess_kwargs()
        self.assertEqual(
            kwargs,
            {"stdin": subprocess.DEVNULL, "creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP},
        )

    def test_windows_uses_subprocess_constants_when_present(self) -> None:
        with mock.patch.object(ftr_trm_converter.os, "name", "nt"), \
                mock.patch.object(subprocess, "CREATE_NO_WINDOW", CREATE_NO_WINDOW, create=True), \
                mock.patch.object(subprocess, "CREATE_NEW_PROCESS_GROUP", CREATE_NEW_PROCESS_GROUP, create=True):
            kwargs = ftr_trm_converter.isolated_subprocess_kwargs()
        self.assertEqual(kwargs["creationflags"], CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)

    def test_posix_only_detaches_stdin(self) -> None:
        with mock.patch.object(ftr_trm_converter.os, "name", "posix"):
            kwargs = ftr_trm_transcribe.isolated_subprocess_kwargs()
        self.assertEqual(kwargs, {"stdin": subprocess.DEVNULL})


class TranscribeRunCommandTests(unittest.TestCase):
    def test_passes_isolation_kwargs(self) -> None:
        with mock.patch.object(ftr_trm_converter.os, "name", "nt"), \
                mock.patch.object(ftr_trm_transcribe.subprocess, "run", return_value=completed(0)) as run:
            ftr_trm_transcribe.run_command(["ffmpeg", "-version"], label="ffmpeg")
        kwargs = run.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["creationflags"], CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)

    def test_interrupted_exit_code_explained(self) -> None:
        for code in STATUS_CONTROL_C_EXIT_CODES:
            with self.subTest(code=code), \
                    mock.patch.object(ftr_trm_transcribe.subprocess, "run", return_value=completed(code)):
                with self.assertRaises(ftr_trm_transcribe.PipelineError) as ctx:
                    ftr_trm_transcribe.run_command(["ffmpeg"], label="split section x.flac")
                message = str(ctx.exception)
                self.assertIn(str(code), message)
                self.assertIn("Windows console close/Ctrl+C signal", message)
                self.assertIn("not a bad file", message)

    def test_ordinary_failure_message_unchanged(self) -> None:
        with mock.patch.object(ftr_trm_transcribe.subprocess, "run", return_value=completed(1, "boom")):
            with self.assertRaises(ftr_trm_transcribe.PipelineError) as ctx:
                ftr_trm_transcribe.run_command(["ffmpeg"], label="ffmpeg")
        self.assertEqual(str(ctx.exception), "ffmpeg failed with exit code 1:\nboom")

    def test_probe_duration_passes_isolation_kwargs(self) -> None:
        proc = subprocess.CompletedProcess(args=[], returncode=0, stdout="12.5\n", stderr="")
        with mock.patch.object(ftr_trm_converter.os, "name", "posix"), \
                mock.patch.object(ftr_trm_transcribe.subprocess, "run", return_value=proc) as run:
            self.assertEqual(ftr_trm_transcribe.probe_duration(Path("a.flac"), "ffprobe"), 12.5)
        self.assertIs(run.call_args.kwargs["stdin"], subprocess.DEVNULL)


class ConverterRunCommandTests(unittest.TestCase):
    def test_passes_isolation_kwargs(self) -> None:
        with mock.patch.object(ftr_trm_converter.os, "name", "nt"), \
                mock.patch.object(ftr_trm_converter.subprocess, "run", return_value=completed(0)) as run:
            ftr_trm_converter.run_command(["ffprobe"], label="ffprobe", log_output=False)
        kwargs = run.call_args.kwargs
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["creationflags"], CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)

    def test_interrupted_exit_code_explained(self) -> None:
        for code in STATUS_CONTROL_C_EXIT_CODES:
            with self.subTest(code=code), \
                    mock.patch.object(ftr_trm_converter.subprocess, "run", return_value=completed(code)):
                with self.assertRaises(ftr_trm_converter.ConverterError) as ctx:
                    ftr_trm_converter.run_command(["ffmpeg"], label="decode", log_output=False)
                message = str(ctx.exception)
                self.assertIn(str(code), message)
                self.assertIn("Windows console close/Ctrl+C signal", message)


if __name__ == "__main__":
    unittest.main()
