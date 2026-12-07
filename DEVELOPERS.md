# Developer guide

Notes for working on the FTR / TRM Transcriber. For using it, see
[README.md](README.md) and [WINDOWS_README.md](WINDOWS_README.md).

## Repository layout

| Component | Role |
|---|---|
| `ftr_trm_converter.py` | Decode `.trm` chunks to split-channel FLAC (ffmpeg) |
| `ftr_trm_transcribe.py` | Run whisper.cpp per channel, merge transcripts |
| `trm_to_text.py` | One-step convert + transcribe wrapper (command line) |
| `trm_stt_app.py` | Drag-and-drop desktop GUI (Tkinter) |
| `run_log.py` | Appends each run's output to `<folder>/stt/run.log` and the app log |
| `setup_deps.py` | One-time download of the offline runtime (`setup.bat`) |
| `version.py` | The app version (`APP_VERSION`) |
| `update_check.py` | Asks GitHub whether a newer release exists |
| `update_app.py` | Downloads and installs a release in place (app and `update.bat`) |
| `telemetry.py`, `usage_stats.py` | Usage reporting for licence management |

More detail on the pipeline: [FTR_TRM_STT_PIPELINE.md](FTR_TRM_STT_PIPELINE.md)
and [FTR_TRM_CONVERTER.md](FTR_TRM_CONVERTER.md).

The downloaded binaries (`bin/`), models (`models/`) and Python libraries
(`vendor/`) are not in the repository; `setup_deps.py` fetches them. Court
recordings and generated transcripts are gitignored; never commit them.

## Command line

```bash
python3 trm_to_text.py <folder-of-trm-files>
```

Outputs land under `<folder>/stt/`: per-channel transcripts plus a merged,
channel-labelled session transcript (`merged/<name>_merged_postprocessed.txt`).
Recordings longer than 15 minutes are split into sections of up to 15 minutes
(a transcript per section, correct global timestamps, and a recombined
per-channel transcript); tune with `--section-minutes N`.

## Tests

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

Standard library only, and no network: HTTP calls are mocked or injected, so
running the suite never contacts GitHub or the telemetry endpoint. The GUI
flow tests stub out tkinter.

## Releasing an update

1. Bump `APP_VERSION` in `version.py` (e.g. `1.0.1`) and push.
2. On GitHub, create a release whose tag is that version with a leading `v`
   (`v1.0.1`) and publish it.

The `Release zip` GitHub Action then attaches **`FTR-TRM-Transcriber.zip`**
to the release: what users download, via the link in the user docs
(`releases/latest/download/FTR-TRM-Transcriber.zip`). Check it appears under
the release's Assets. Keep the name: the docs link to it.

What goes in that zip (and in GitHub's source archive, which the updater
uses) is controlled by `export-ignore` in `.gitattributes`: developer files
such as `tests/` and this guide are left out.

Running apps then offer the update and, if the user agrees, download and
install it themselves; `update.bat` does the same from outside the app.

The tag must match `version.py`. If the tag is higher than the code's
version, updated installs keep being offered the same update.

`.bat` files are stored with CRLF line endings (`.gitattributes`), because
`cmd.exe` mis-handles labels in LF-only batch files.
