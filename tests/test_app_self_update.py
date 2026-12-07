"""Drive the app's real self-update methods with tkinter stubbed out.

The GUI can't open here (and widgets aren't the point): these tests run the
actual TranscriberApp update flow -- prompt -> download -> install -> setup ->
restart -- against a temporary install folder, with the network, dialogs and
process launch faked. Nothing touches GitHub or the real repo folder.
"""
from __future__ import annotations

import functools
import importlib
import queue
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from update_check import Release

_TK_STUBS = {name: mock.MagicMock() for name in ("tkinter", "tkinter.filedialog",
                                                 "tkinter.messagebox", "tkinter.ttk")}


def _import_app():
    with mock.patch.dict(sys.modules, _TK_STUBS):
        sys.modules.pop("trm_stt_app", None)
        app_mod = importlib.import_module("trm_stt_app")
    sys.modules.pop("trm_stt_app", None)
    return app_mod


class _SyncThread:
    """Runs a Thread's target immediately, so the flow is deterministic."""
    def __init__(self, target=None, args=(), daemon=None):
        self._target, self._args = target, args
    def start(self):
        self._target(*self._args)


class SelfUpdateFlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app_mod = _import_app()
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.install = base / "install"
        self.install.mkdir()
        (self.install / "trm_stt_app.py").write_text("# old\n")
        (self.install / "models").mkdir()
        (self.install / "models" / "m.bin").write_text("MODEL")
        self.zip_path = base / "release.zip"
        with zipfile.ZipFile(self.zip_path, "w") as zf:
            zf.writestr("ftr-trm-transcriber-1.0.1/trm_stt_app.py", "# new\n")
            zf.writestr("ftr-trm-transcriber-1.0.1/setup_deps.py", "print('setup ran')\n")
        self.release = Release("1.0.1", "v1.0.1", "https://example.test/r")

        app = self.app_mod.TranscriberApp.__new__(self.app_mod.TranscriberApp)
        app.root = mock.MagicMock()
        app.proc = None
        app.updating = False
        app.log_queue = queue.Queue()
        app.app_log = mock.MagicMock()
        app.run_btn, app.open_btn, app.progress = (mock.MagicMock() for _ in range(3))
        app._set_status = mock.MagicMock()
        app._append_log = mock.MagicMock()
        self.app = app

        import update_app
        def fake_download(url, dest):
            dest.write_bytes(self.zip_path.read_bytes())
        self.patches = [
            mock.patch.object(self.app_mod, "ROOT", self.install),
            # Independent of the repo's real version.py: the install is 1.0.0.
            mock.patch.object(self.app_mod, "APP_VERSION", "1.0.0"),
            mock.patch.object(self.app_mod, "messagebox", mock.MagicMock()),
            mock.patch.object(self.app_mod.threading, "Thread", _SyncThread),
            # Fake only the app's own `subprocess` name (used to relaunch); the
            # updater's setup step still really runs the new setup_deps.py.
            mock.patch.object(self.app_mod, "subprocess",
                              types.SimpleNamespace(Popen=mock.MagicMock())),
            mock.patch.object(update_app, "run_update",
                              functools.partial(update_app.run_update, download=fake_download)),
        ]
        for p in self.patches:
            p.start()
        self.msg = self.app_mod.messagebox
        self.popen = self.app_mod.subprocess.Popen  # the relaunch

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self._tmp.cleanup()

    def _drain(self) -> list[str]:
        """What the UI thread's log pump would do: run callbacks, collect text."""
        text = []
        while True:
            try:
                item = self.app.log_queue.get_nowait()
            except queue.Empty:
                return text
            item() if callable(item) else text.append(item)

    def _accept_and_run(self) -> list[str]:
        self.msg.askyesno.return_value = True
        self.app._show_update_alert(self.release)
        return self._drain()

    def test_yes_downloads_installs_runs_setup_and_restarts(self) -> None:
        log = self._accept_and_run()
        self.assertEqual((self.install / "trm_stt_app.py").read_text(), "# new\n")
        self.assertEqual((self.install / "models" / "m.bin").read_text(), "MODEL")
        self.assertTrue(any("setup ran" in l for l in log), log)
        self.assertTrue(any("Update complete" in l for l in log), log)
        self.msg.showinfo.assert_called_once()
        self.popen.assert_called_once_with(
            [sys.executable, str(self.install / "trm_stt_app.py")], cwd=str(self.install))
        self.app.root.destroy.assert_called_once()

    def test_no_changes_nothing(self) -> None:
        self.msg.askyesno.return_value = False
        self.app._show_update_alert(self.release)
        self._drain()
        self.assertEqual((self.install / "trm_stt_app.py").read_text(), "# old\n")
        self.app.root.destroy.assert_not_called()
        self.assertFalse(self.app.updating)

    def test_failure_reports_and_does_not_restart(self) -> None:
        import update_app
        with mock.patch.object(update_app, "run_update", lambda *a, **k: 1):
            self.msg.askyesno.return_value = True
            self.app._show_update_alert(self.release)
            self._drain()
        self.msg.showerror.assert_called_once()
        self.app.root.destroy.assert_not_called()
        self.popen.assert_not_called()
        self.assertFalse(self.app.updating)
        self.app.run_btn.state.assert_called_with(["!disabled"])

    def test_no_update_during_a_transcription(self) -> None:
        self.app.proc = object()
        self.msg.askyesno.return_value = True
        self.app._show_update_alert(self.release)
        self._drain()
        self.assertEqual((self.install / "trm_stt_app.py").read_text(), "# old\n")
        self.msg.showinfo.assert_called_once()
        self.app.root.destroy.assert_not_called()

    def test_launch_check_hands_prompt_to_ui_thread(self) -> None:
        with mock.patch("update_check.check_for_update", return_value=self.release):
            self.app_mod._update_check_on_launch(self.app)
        item = self.app.log_queue.get_nowait()
        self.assertTrue(callable(item))
        self.app.root.after.assert_not_called()


if __name__ == "__main__":
    unittest.main()
