#!/usr/bin/env python3
"""FTR / TRM Transcriber - drag-and-drop desktop app.

A minimal Tkinter GUI for court transcribers on Windows:

    1. Drop a folder of .trm files onto the window (or click Browse).
    2. Pick a model (defaults to the one installed by setup).
    3. Click Transcribe and watch progress.
    4. Open the output folder when it finishes.

It runs the existing local pipeline (trm_to_text.py -> ftr_trm_transcribe.py)
as a subprocess and streams its log into the window. Transcription is local and
works without internet once setup_deps.py has downloaded the engine.
"""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Make a setup-vendored drag-and-drop library importable, if present.
_VENDOR_LIBS = ROOT / "vendor" / "pylibs"
if _VENDOR_LIBS.is_dir():
    sys.path.insert(0, str(_VENDOR_LIBS))

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

try:  # optional - installed by setup_deps.py for true drag-and-drop
    from tkinterdnd2 import DND_FILES, TkinterDnD

    _HAS_DND = True
except Exception:  # pragma: no cover - absence is expected on a bare install
    DND_FILES = None
    TkinterDnD = None
    _HAS_DND = False

from run_log import RunLog
from version import APP_VERSION

MODEL_ALIASES = {
    "base.en": "ggml-base.en.bin",
    "small.en": "ggml-small.en.bin",
    "medium.en": "ggml-medium.en.bin",
    "large-v3": "ggml-large-v3.bin",
}
DEFAULT_MODEL = "small.en"
TRM_SUFFIXES = {".trm", ".ftr"}


def tool_name(base: str) -> str:
    return f"{base}.exe" if os.name == "nt" else base


def available_models() -> list[str]:
    models_dir = ROOT / "models"
    found = [alias for alias, name in MODEL_ALIASES.items() if (models_dir / name).is_file()]
    return found


def missing_dependencies() -> list[str]:
    missing: list[str] = []
    if not (ROOT / "bin" / tool_name("ffmpeg")).is_file():
        missing.append("ffmpeg")
    if not (ROOT / "bin" / tool_name("whisper-cli")).is_file():
        missing.append("whisper-cli")
    if not available_models():
        missing.append("a whisper model")
    return missing


def folder_has_trm(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any(p.suffix.lower() in TRM_SUFFIXES for p in path.iterdir() if p.is_file())


def parse_drop(data: str) -> str | None:
    """tkdnd hands paths as a possibly brace-wrapped, space-joined string."""
    data = data.strip()
    if not data:
        return None
    if data.startswith("{") and data.endswith("}"):
        data = data[1:-1]
    # First token only; a folder path won't be split if brace-wrapped.
    return data.split("} {")[0].strip("{}").strip()


def _hidden_window_kwargs() -> dict:
    """Popen kwargs that keep a child process from flashing a console window."""
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()  # type: ignore[attr-defined]
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW  # type: ignore[attr-defined]
    return {
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
        "startupinfo": startupinfo,
    }


class TranscriberApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.proc: subprocess.Popen[str] | None = None
        self.log_queue: "queue.Queue[object]" = queue.Queue()
        self.input_dir: Path | None = None
        self.output_dir: Path | None = None
        self.run_log: RunLog | None = None
        self.updating = False
        # Central, always-on log of everything shown in the main window,
        # appended across every session (separate from the per-run stt/run.log).
        self.app_log = RunLog.open(ROOT, filename="trm_app.log")
        self.app_log.write(
            f"\n########## App started "
            f"{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ##########\n"
        )

        root.title("FTR / TRM Transcriber")
        root.geometry("720x560")
        root.minsize(620, 480)

        self._build_ui()
        self._poll_log()
        self._check_setup()

    # -- UI construction ----------------------------------------------------
    def _build_ui(self) -> None:
        pad = {"padx": 12, "pady": 6}
        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)

        ttk.Label(
            top, text="Transcribe For-The-Record (.trm) court recordings",
            font=("Segoe UI", 13, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            top,
            text="100% local - audio never leaves this computer.",
            foreground="#446644",
        ).pack(anchor="w")

        # Drop / browse target
        self.drop = tk.Label(
            self.root,
            text=self._drop_prompt(),
            relief="ridge", borderwidth=2, height=5,
            bg="#f0f4f8", fg="#334", cursor="hand2",
            wraplength=660, justify="center",
        )
        self.drop.pack(fill="x", padx=12, pady=8)
        self.drop.bind("<Button-1>", lambda _e: self._browse())
        if _HAS_DND:
            self.drop.drop_target_register(DND_FILES)
            self.drop.dnd_bind("<<Drop>>", self._on_drop)

        # Options row
        opts = ttk.Frame(self.root)
        opts.pack(fill="x", **pad)

        ttk.Label(opts, text="Model:").grid(row=0, column=0, sticky="w")
        self.model_var = tk.StringVar()
        self.model_box = ttk.Combobox(opts, textvariable=self.model_var,
                                       width=14, state="readonly")
        self.model_box.grid(row=0, column=1, sticky="w", padx=(4, 20))

        self.overwrite_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Overwrite existing output",
                        variable=self.overwrite_var).grid(row=0, column=2, sticky="w")

        # Advanced (jobs / threads)
        adv = ttk.LabelFrame(self.root, text="Advanced")
        adv.pack(fill="x", padx=12, pady=4)
        ttk.Label(adv, text="Parallel channels:").grid(row=0, column=0, sticky="w", padx=6, pady=4)
        self.jobs_var = tk.IntVar(value=4)
        ttk.Spinbox(adv, from_=1, to=8, width=5, textvariable=self.jobs_var).grid(
            row=0, column=1, sticky="w")
        ttk.Label(adv, text="Threads per channel:").grid(row=0, column=2, sticky="w", padx=6)
        self.threads_var = tk.IntVar(value=6)
        ttk.Spinbox(adv, from_=1, to=32, width=5, textvariable=self.threads_var).grid(
            row=0, column=3, sticky="w")

        # Action buttons
        actions = ttk.Frame(self.root)
        actions.pack(fill="x", **pad)
        self.run_btn = ttk.Button(actions, text="Transcribe", command=self._start)
        self.run_btn.pack(side="left")
        self.cancel_btn = ttk.Button(actions, text="Cancel", command=self._cancel,
                                     state="disabled")
        self.cancel_btn.pack(side="left", padx=6)
        self.open_btn = ttk.Button(actions, text="Open output folder",
                                   command=self._open_output, state="disabled")
        self.open_btn.pack(side="left", padx=6)

        self.progress = ttk.Progressbar(self.root, mode="indeterminate")
        self.progress.pack(fill="x", padx=12)

        # Log
        logframe = ttk.Frame(self.root)
        logframe.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        self.log = tk.Text(logframe, height=12, wrap="word", state="disabled",
                           bg="#101418", fg="#d8e0e8", font=("Consolas", 9))
        scroll = ttk.Scrollbar(logframe, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.status = ttk.Label(self.root, text="Ready", relief="sunken", anchor="w")
        self.status.pack(fill="x", side="bottom")

    def _drop_prompt(self) -> str:
        if _HAS_DND:
            return "Drop a folder of .trm files here\n(or click to browse)"
        return "Click here to choose a folder of .trm files"

    # -- Setup / model state ------------------------------------------------
    def _check_setup(self) -> None:
        missing = missing_dependencies()
        models = available_models()
        if models:
            self.model_box["values"] = models
            self.model_var.set(DEFAULT_MODEL if DEFAULT_MODEL in models else models[0])
        if missing:
            self.run_btn.state(["disabled"])
            self._set_status("Setup required - run setup.bat")
            messagebox.showwarning(
                "Setup required",
                "This tool still needs its offline engine installed:\n\n"
                f"  Missing: {', '.join(missing)}\n\n"
                "Close this window and run setup.bat once (it needs internet).\n"
                "After that, the transcriber works entirely offline.",
            )

    # -- Input selection ----------------------------------------------------
    def _browse(self) -> None:
        chosen = filedialog.askdirectory(title="Choose a folder containing .trm files")
        if chosen:
            self._set_input(Path(chosen))

    def _on_drop(self, event: "tk.Event") -> None:  # type: ignore[type-arg]
        raw = parse_drop(event.data)
        if raw:
            self._set_input(Path(raw))

    def _set_input(self, path: Path) -> None:
        if not path.is_dir():
            path = path.parent
        if not folder_has_trm(path):
            messagebox.showerror(
                "No .trm files",
                f"No .trm or .ftr files were found in:\n{path}\n\n"
                "Choose the folder the distributor delivered.",
            )
            return
        self.input_dir = path
        count = sum(1 for p in path.iterdir()
                    if p.is_file() and p.suffix.lower() in TRM_SUFFIXES)
        self.drop.configure(
            text=f"Selected: {path}\n{count} recording chunk(s) found",
            bg="#e6f2e6",
        )
        self.open_btn.state(["disabled"])
        self._set_status(f"Ready to transcribe {count} chunk(s)")

    # -- Run pipeline -------------------------------------------------------
    def _start(self) -> None:
        if self.proc is not None or self.updating:
            return
        if not self.input_dir:
            messagebox.showinfo("Choose a folder first",
                                "Drop or browse to a folder of .trm files.")
            return
        model = self.model_var.get() or DEFAULT_MODEL
        self.output_dir = self.input_dir / "stt"

        argv = [
            sys.executable, str(ROOT / "trm_to_text.py"), str(self.input_dir),
            "--model", model,
            "--parallel-jobs", str(self.jobs_var.get()),
            "--threads", str(self.threads_var.get()),
        ]
        if self.overwrite_var.get():
            argv.append("--overwrite")

        self._clear_log()
        self.run_log = RunLog.open(self.output_dir)
        self.run_log.write_header(self.input_dir, model, argv)
        if self.run_log.enabled:
            log_note = f"Log file: {self.run_log.path}\n"
        else:
            log_note = (f"Note: could not write the log file {self.run_log.path} "
                        f"({self.run_log.error}). Continuing without it.\n")
        self._append_log(f"Transcribing: {self.input_dir}\nModel: {model}\n{log_note}\n")
        self._set_running(True)

        threading.Thread(target=self._run_worker, args=(argv, self.run_log),
                         daemon=True).start()

    def _run_worker(self, argv: list[str], run_log: RunLog) -> None:
        try:
            self._run_subprocess(argv, run_log)
        finally:
            run_log.close()
            self.log_queue.put(None)  # sentinel: finished

    def _emit(self, text: str, run_log: RunLog) -> None:
        run_log.write(text)
        self.log_queue.put(text)

    def _run_subprocess(self, argv: list[str], run_log: RunLog) -> None:
        try:
            self.proc = subprocess.Popen(
                argv, cwd=str(ROOT), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1,
                **_hidden_window_kwargs(),
            )
        except OSError as exc:
            self._emit(f"\nFailed to start transcription: {exc}\n", run_log)
            return

        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self._emit(line, run_log)
        code = self.proc.wait()
        self._emit(f"\n[exit code {code}]\n", run_log)

    # -- Log pump -----------------------------------------------------------
    def _poll_log(self) -> None:
        try:
            while True:
                item = self.log_queue.get_nowait()
                if item is None:
                    self._on_finished()
                elif callable(item):
                    item()  # UI work handed over from a background thread
                else:
                    self._append_log(item)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_log)

    def _on_finished(self) -> None:
        code = self.proc.returncode if self.proc else 1
        self.proc = None
        self._set_running(False)
        if code == 0:
            self._set_status("Done")
            self.open_btn.state(["!disabled"])
            if self.output_dir:
                threading.Thread(
                    target=self._report_usage, args=(self.output_dir,), daemon=True
                ).start()
            messagebox.showinfo(
                "Transcription complete",
                f"Transcripts written to:\n{self.output_dir}\n\n"
                "The merged transcript is under the 'merged' folder.",
            )
        else:
            self._set_status(f"Failed (exit {code})")
            messagebox.showerror(
                "Transcription failed",
                "The run did not finish successfully. See the log for details."
                + self._log_hint(),
            )

    def _log_hint(self) -> str:
        if self.run_log and self.run_log.error is None:
            return (f"\n\nThe log is also saved in run.log:\n{self.run_log.path}\n\n"
                    "Please send that file when reporting a problem.")
        return ""

    def _cancel(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            self._append_log("\nCancelling...\n")

    # -- Small UI helpers ---------------------------------------------------
    def _set_running(self, running: bool) -> None:
        if running:
            self.run_btn.state(["disabled"])
            self.cancel_btn.state(["!disabled"])
            self.open_btn.state(["disabled"])
            self.progress.start(12)
            self._set_status("Transcribing...")
        else:
            self.run_btn.state(["!disabled"])
            self.cancel_btn.state(["disabled"])
            self.progress.stop()

    def _open_output(self) -> None:
        if not self.output_dir or not self.output_dir.is_dir():
            messagebox.showinfo("No output yet", "Run a transcription first.")
            return
        target = str(self.output_dir)
        try:
            if os.name == "nt":
                os.startfile(target)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen(["xdg-open", target])
        except OSError as exc:
            messagebox.showerror("Could not open folder", str(exc))

    def _set_status(self, text: str) -> None:
        self.status.configure(text=text)

    def _clear_log(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def _append_log(self, text: str) -> None:
        self.app_log.write(text)
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")

    # -- Usage telemetry ----------------------------------------------------
    # -- Self-update ----------------------------------------------------------
    def _show_update_alert(self, release) -> None:
        """Offer the newer release; on Yes, download and install it, then restart."""
        self._append_log(f"[update] version {release.version} is available\n")
        message = (
            "A newer version of the transcriber is available.\n\n"
            f"You have:  {APP_VERSION}\n"
            f"Latest:    {release.version}\n\n"
            "Download and install it now? The transcriber will restart when\n"
            "it is done. Your models and settings are kept."
        )
        try:
            if messagebox.askyesno("Update available", message):
                self._start_self_update(release)
            else:
                self._append_log("[update] skipped; you'll be asked again next time.\n")
        except Exception:
            pass  # never let the update prompt break the app

    def _start_self_update(self, release) -> None:
        if self.proc is not None:
            messagebox.showinfo(
                "Transcription in progress",
                "The update will be offered again the next time you open the "
                "transcriber, once this transcription has finished.",
            )
            return
        self.updating = True
        self.run_btn.state(["disabled"])
        self.open_btn.state(["disabled"])
        self.progress.start(12)
        self._set_status(f"Updating to version {release.version}...")
        threading.Thread(
            target=self._self_update_worker, args=(release,), daemon=True
        ).start()

    def _self_update_worker(self, release) -> None:
        """Background thread: download, install and set up the release."""
        put = self.log_queue.put
        try:
            import update_app as ua

            def run_setup(root: Path) -> int:
                return ua.run_streaming(
                    [sys.executable, str(root / "setup_deps.py")], root, put,
                    **_hidden_window_kwargs(),
                )

            code = ua.run_update(
                ROOT, APP_VERSION,
                lookup=lambda: release,      # already found by the launch check
                confirm=lambda: True,        # the user just said Yes
                run_setup=run_setup,
                log=lambda line: put(f"[update] {line}\n"),
            )
        except Exception as exc:
            put(f"[update] failed: {exc}\n")
            code = 1
        put(lambda: self._on_self_update_done(code, release))

    def _on_self_update_done(self, code: int, release) -> None:
        self.progress.stop()
        if code == 0:
            self._set_status(f"Updated to version {release.version}")
            messagebox.showinfo(
                "Update installed",
                f"Updated to version {release.version}.\n\n"
                "The transcriber will now restart.",
            )
            self._restart()
            return
        self.updating = False
        self.run_btn.state(["!disabled"])
        self._set_status("Update did not complete")
        messagebox.showerror(
            "Update did not complete",
            "See the log for details. You'll be offered the update again the "
            "next time you open the transcriber, or you can run update.bat.",
        )

    def _restart(self) -> None:
        """Start the updated app, then close this (old) one."""
        import update_app as ua

        try:
            subprocess.Popen(ua.restart_command(ROOT, sys.executable), cwd=str(ROOT))
        except OSError as exc:
            messagebox.showerror(
                "Could not restart",
                f"{exc}\n\nThe update is installed. Start the transcriber "
                "again with run.bat.",
            )
        self.app_log.close()
        self.root.destroy()

    def _probe_audio(self, path: Path) -> float | None:
        """Duration of an audio file in seconds, via the bundled ffprobe."""
        try:
            import shutil

            from ftr_trm_transcribe import bundled_tool, probe_duration

            ffprobe = bundled_tool("ffprobe") or shutil.which("ffprobe") or "ffprobe"
            return probe_duration(Path(path), str(ffprobe))
        except Exception:
            return None

    def _report_usage(self, output_dir: Path) -> None:
        """After a successful run, send its words + audio minutes to the Sheet.

        Runs on a worker thread. On send failure the event is queued locally and
        flushed on the next launch. Never disrupts the app.
        """
        try:
            import usage_stats as us

            from telemetry import send_event

            state_path = us.default_state_path(ROOT)
            state = us.load_state(state_path)
            words = us.count_words(output_dir)
            seconds = us.audio_seconds(output_dir, self._probe_audio)
            event = us.record_run(state, words, seconds)
            if not send_event(event, version=APP_VERSION, blocking=True):
                us.queue_event(state, event)
            us.save_state(state_path, state)
        except Exception:
            pass  # usage accounting must never disrupt the app


def _telemetry_on_launch() -> None:
    """On startup: flush any offline-queued run events, then report the totals
    retrieved from the last session as a 'launch' event. Fire-and-forget."""
    try:
        import usage_stats as us

        from telemetry import send_event

        state_path = us.default_state_path(ROOT)
        state = us.load_state(state_path)
        us.ensure_install_id(state)
        still_pending = []
        for event in us.take_pending(state):
            if not send_event(event, version=APP_VERSION, blocking=True):
                still_pending.append(event)
        if still_pending:
            state["pending"] = still_pending
        send_event(us.launch_summary(state), version=APP_VERSION, blocking=True)
        us.save_state(state_path, state)
    except Exception:
        pass  # telemetry must never stop the app from launching


def _update_check_on_launch(app: "TranscriberApp") -> None:
    """Ask GitHub whether a newer release exists; if so, prompt the user to
    update (on the UI thread) with a link to the repository. Fire-and-forget:
    any failure leaves the app running normally."""
    try:
        from update_check import check_for_update

        release = check_for_update(APP_VERSION)
        if release is not None:
            app.log_queue.put(lambda: app._show_update_alert(release))
    except Exception:
        pass  # an update check must never disrupt the app


def main() -> int:
    threading.Thread(target=_telemetry_on_launch, daemon=True).start()
    root = TkinterDnD.Tk() if _HAS_DND else tk.Tk()
    app = TranscriberApp(root)
    threading.Thread(
        target=_update_check_on_launch, args=(app,), daemon=True
    ).start()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
