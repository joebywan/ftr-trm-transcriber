"""Tests for run_log.RunLog - the per-run log file written by the GUI."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from run_log import RunLog  # noqa: E402


class RunLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.out = self.tmp / "case" / "stt"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _read(self) -> str:
        return (self.out / "run.log").read_text(encoding="utf-8")

    def test_creates_missing_stt_dir(self) -> None:
        self.assertFalse(self.out.exists())
        log = RunLog.open(self.out)
        self.assertTrue(log.enabled)
        log.close()
        self.assertEqual(log.path, self.out / "run.log")
        self.assertTrue((self.out / "run.log").is_file())

    def test_header_contains_input_model_and_argv(self) -> None:
        log = RunLog.open(self.out)
        log.write_header(Path("C:/cases/abc"), "small.en",
                         ["python", "trm_to_text.py", "C:/cases/abc", "--model", "small.en"])
        log.close()
        text = self._read()
        self.assertIn("C:/cases/abc", text)
        self.assertIn("small.en", text)
        self.assertIn("trm_to_text.py", text)
        self.assertIn("--model", text)
        self.assertRegex(text, r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}")

    def test_lines_are_flushed_as_written(self) -> None:
        log = RunLog.open(self.out)
        try:
            log.write("first line\n")
            # Readable before close -> flushed.
            self.assertIn("first line", self._read())
            log.write("\n[exit code 3]\n")
            self.assertIn("[exit code 3]", self._read())
        finally:
            log.close()

    def test_second_run_appends(self) -> None:
        first = RunLog.open(self.out)
        first.write_header(Path("in"), "small.en", ["a"])
        first.write("run one output\n")
        first.close()
        second = RunLog.open(self.out)
        second.write_header(Path("in"), "medium.en", ["b"])
        second.write("run two output\n")
        second.close()
        text = self._read()
        self.assertIn("run one output", text)
        self.assertIn("run two output", text)
        self.assertLess(text.index("run one output"), text.index("run two output"))

    def test_unencodable_text_does_not_raise(self) -> None:
        log = RunLog.open(self.out)
        log.write("bad surrogate \udcff here\n")
        log.close()
        self.assertIn("here", self._read())

    def test_unopenable_path_returns_disabled_writer(self) -> None:
        # A regular file where the stt directory should be -> mkdir/open fails.
        blocker = self.tmp / "blocked"
        blocker.write_text("not a dir")
        log = RunLog.open(blocker / "stt")
        self.assertFalse(log.enabled)
        self.assertTrue(log.error)
        # All operations are silent no-ops.
        log.write_header(Path("in"), "small.en", ["a"])
        log.write("ignored\n")
        log.close()
        log.close()


if __name__ == "__main__":
    unittest.main()
