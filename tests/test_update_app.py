"""Tests for the in-place updater (update_app.py).

Pure stdlib unittest. No network: release lookup, download, confirmation and
the post-update setup step are all injected.
"""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

import update_app as ua
from update_check import Release

PREFIX = "ftr-trm-transcriber-1.0.1"


def make_release_zip(path: Path, files: dict[str, str], prefix: str = PREFIX) -> Path:
    """Build a zip shaped like a GitHub 'Source code (zip)': one top folder."""
    with zipfile.ZipFile(path, "w") as zf:
        for rel, text in files.items():
            zf.writestr(f"{prefix}/{rel}", text)
    return path


NEW_FILES = {
    "trm_stt_app.py": "# new app\n",
    "version.py": 'APP_VERSION = "1.0.1"\n',
    "update.bat": "@echo off\r\n",
    "docs/NEW.md": "new doc\n",
}


class ArchiveUrlTests(unittest.TestCase):
    def test_tag_archive_url(self) -> None:
        self.assertEqual(
            ua.archive_url("v1.0.1", repo="o/r"),
            "https://github.com/o/r/archive/refs/tags/v1.0.1.zip",
        )


class FindSourceRootTests(unittest.TestCase):
    def test_finds_single_top_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / PREFIX
            root.mkdir()
            (root / "trm_stt_app.py").write_text("x")
            self.assertEqual(ua.find_source_root(Path(tmp)), root)

    def test_none_when_not_the_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "something-else").mkdir()
            self.assertIsNone(ua.find_source_root(Path(tmp)))


class InstallFilesTests(unittest.TestCase):
    def test_overwrites_adds_and_protects(self) -> None:
        with tempfile.TemporaryDirectory() as s, tempfile.TemporaryDirectory() as d:
            src, dst = Path(s), Path(d)
            (src / "trm_stt_app.py").write_text("new")
            (src / "sub").mkdir()
            (src / "sub" / "a.txt").write_text("added")
            # Things a release must never overwrite, even if present in it:
            (src / "bin").mkdir()
            (src / "bin" / "ffmpeg.exe").write_text("FROM ZIP")
            (src / "usage_state.json").write_text("FROM ZIP")

            (dst / "trm_stt_app.py").write_text("old")
            (dst / "bin").mkdir()
            (dst / "bin" / "ffmpeg.exe").write_text("REAL ENGINE")
            (dst / "usage_state.json").write_text("REAL STATE")

            copied = ua.install_files(src, dst)

            self.assertEqual((dst / "trm_stt_app.py").read_text(), "new")
            self.assertEqual((dst / "sub" / "a.txt").read_text(), "added")
            self.assertEqual((dst / "bin" / "ffmpeg.exe").read_text(), "REAL ENGINE")
            self.assertEqual((dst / "usage_state.json").read_text(), "REAL STATE")
            self.assertIn("trm_stt_app.py", copied)
            self.assertNotIn("usage_state.json", copied)


class RunUpdateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.root = base / "install"
        self.root.mkdir()
        (self.root / "trm_stt_app.py").write_text("# old app\n")
        (self.root / "models").mkdir()
        (self.root / "models" / "ggml-small.en.bin").write_text("MODEL")
        (self.root / "usage_state.json").write_text('{"install_id": "keep"}')
        self.zip_path = make_release_zip(base / "release.zip", NEW_FILES)
        self.release = Release("1.0.1", "v1.0.1", "https://github.com/o/r/releases/tag/v1.0.1")
        self.downloads: list[str] = []
        self.setup_calls: list[Path] = []
        self.lines: list[str] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _download(self, url: str, dest: Path) -> None:
        self.downloads.append(url)
        dest.write_bytes(self.zip_path.read_bytes())

    def _run(self, current="1.0.0", lookup=None, confirm=True, download=None):
        return ua.run_update(
            self.root, current,
            lookup=lookup or (lambda: self.release),
            download=download or self._download,
            confirm=lambda: confirm,
            run_setup=lambda root: self.setup_calls.append(root) or 0,
            log=self.lines.append,
        )

    def test_installs_newer_release_and_keeps_user_files(self) -> None:
        self.assertEqual(self._run(), 0)
        self.assertEqual(self.downloads, [ua.archive_url("v1.0.1")])
        self.assertEqual((self.root / "trm_stt_app.py").read_text(), "# new app\n")
        self.assertTrue((self.root / "update.bat").is_file())
        self.assertTrue((self.root / "docs" / "NEW.md").is_file())
        self.assertEqual((self.root / "models" / "ggml-small.en.bin").read_text(), "MODEL")
        self.assertEqual((self.root / "usage_state.json").read_text(), '{"install_id": "keep"}')
        self.assertEqual(self.setup_calls, [self.root])

    def test_up_to_date_downloads_nothing(self) -> None:
        self.assertEqual(self._run(current="1.0.1"), 0)
        self.assertEqual(self.downloads, [])
        self.assertEqual((self.root / "trm_stt_app.py").read_text(), "# old app\n")
        self.assertTrue(any("latest version" in line for line in self.lines))

    def test_cannot_reach_github_is_an_error(self) -> None:
        self.assertEqual(self._run(lookup=lambda: None), 1)
        self.assertEqual(self.downloads, [])

    def test_user_cancels(self) -> None:
        self.assertEqual(self._run(confirm=False), 0)
        self.assertEqual(self.downloads, [])
        self.assertEqual((self.root / "trm_stt_app.py").read_text(), "# old app\n")

    def test_download_failure_changes_nothing(self) -> None:
        def boom(url, dest):
            raise OSError("offline")
        self.assertEqual(self._run(download=boom), 1)
        self.assertEqual((self.root / "trm_stt_app.py").read_text(), "# old app\n")
        self.assertEqual(self.setup_calls, [])

    def test_wrong_zip_changes_nothing(self) -> None:
        bad = make_release_zip(Path(self._tmp.name) / "bad.zip", {"README.md": "?"})
        def wrong(url, dest):
            dest.write_bytes(bad.read_bytes())
        self.assertEqual(self._run(download=wrong), 1)
        self.assertEqual((self.root / "trm_stt_app.py").read_text(), "# old app\n")
        self.assertFalse((self.root / "README.md").exists())


class RestartCommandTests(unittest.TestCase):
    def test_relaunches_the_app_with_the_same_python(self) -> None:
        root = Path("C:/apps/transcriber")
        self.assertEqual(
            ua.restart_command(root, "C:/Python/pythonw.exe"),
            ["C:/Python/pythonw.exe", str(root / "trm_stt_app.py")],
        )


class RunStreamingTests(unittest.TestCase):
    def test_streams_lines_and_returns_exit_code(self) -> None:
        import sys
        lines: list[str] = []
        code = ua.run_streaming(
            [sys.executable, "-c", "print('one'); print('two'); raise SystemExit(3)"],
            Path.cwd(), lines.append,
        )
        self.assertEqual(code, 3)
        self.assertEqual([l.strip() for l in lines], ["one", "two"])

    def test_unstartable_command_reports_and_fails(self) -> None:
        lines: list[str] = []
        code = ua.run_streaming(["/no/such/program"], Path.cwd(), lines.append)
        self.assertEqual(code, 1)
        self.assertTrue(any("Could not start" in l for l in lines))


class InAppUpdateTests(RunUpdateTests):
    """The app passes the release it already found and the user's 'Yes'."""

    def test_no_second_prompt_and_no_run_bat_instruction(self) -> None:
        asked = []
        rc = ua.run_update(
            self.root, "1.0.0",
            lookup=lambda: self.release, download=self._download,
            confirm=lambda: asked.append(1) or True,
            run_setup=lambda root: 0, log=self.lines.append,
        )
        self.assertEqual(rc, 0)
        self.assertEqual(asked, [1])  # confirm is the app's stored 'Yes'
        self.assertFalse(any("run.bat" in l for l in self.lines))


class VersionTests(unittest.TestCase):
    def test_single_version_source(self) -> None:
        import version
        from update_check import parse_version
        self.assertTrue(parse_version(version.APP_VERSION))


if __name__ == "__main__":
    unittest.main()
