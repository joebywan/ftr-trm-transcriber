# FTR / TRM Transcriber

Convert For-The-Record `.trm` / `.ftr` court recordings into text, **fully
locally**. The internet is used only once, during setup, to download the
speech engine and a model. After that everything runs offline, so recordings
never leave the machine.

The bundled/downloaded binaries and the whisper models are **not** stored in
this repository — `setup_deps.py` fetches them on first run.

## Quick start (Windows)

1. Install [Python 3](https://www.python.org/downloads/windows/) once (tick
   *Add python.exe to PATH*).
2. Double-click **`setup.bat`** — downloads `ffmpeg`, `whisper.cpp` and the
   `small.en` model (internet needed this once).
3. Double-click **`run.bat`** — opens the drag-and-drop app. Drop a folder of
   `.trm` files, click **Transcribe**, open the output folder.

Full guide: [WINDOWS_README.md](WINDOWS_README.md).

## Command line (any platform)

```bash
python3 trm_to_text.py <folder-of-trm-files>
```

Outputs land under `<folder>/stt/` — per-channel transcripts plus a merged,
channel-labelled session transcript (`merged/<name>_merged_postprocessed.txt`).
Recordings longer than 15 minutes are automatically split into ≤15-minute
sections (with a transcript per section, correct global timestamps, and a
recombined per-channel transcript); tune with `--section-minutes N`.

## How it works

| Component | Role |
|---|---|
| `ftr_trm_converter.py` | Decode `.trm` chunks → split-channel FLAC (ffmpeg) |
| `ftr_trm_transcribe.py` | Run whisper.cpp per channel, merge transcripts |
| `trm_to_text.py` | One-step convert + transcribe wrapper |
| `trm_stt_app.py` | Drag-and-drop desktop GUI (Tkinter) |
| `run_log.py` | GUI helper: appends each run's output to `<folder>/stt/run.log` |
| `setup_deps.py` | One-time online download of the offline runtime |

More detail: [FTR_TRM_STT_PIPELINE.md](FTR_TRM_STT_PIPELINE.md) and
[FTR_TRM_CONVERTER.md](FTR_TRM_CONVERTER.md).

## Privacy

Only `setup_deps.py` (via `setup.bat`) uses the network. The converter,
transcriber and GUI make no network calls — all processing is on-device.
Court audio and generated transcripts are gitignored and never committed.

## Releasing an update

1. Bump `APP_VERSION` in `version.py` (e.g. `1.0.1`) and push.
2. On GitHub, create a release whose tag is that version with a leading `v`
   (`v1.0.1`) and publish it.

Running apps then show "Update available" and, if the user agrees, download
and install it themselves (or `update.bat` does; see WINDOWS_README.md,
*Updating*). The tag must match `version.py`: if the
tag is higher than the code's version, updated installs keep being offered
the same update.
