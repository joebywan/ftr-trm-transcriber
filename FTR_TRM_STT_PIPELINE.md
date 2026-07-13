# FTR / TRM Speech-to-Text Pipeline

This directory now has a local STT wrapper:

```text
ftr_trm_transcribe.py
```

It reuses `ftr_trm_converter.py` to convert `.trm` chunks, defaults to
split-channel FLAC, runs one STT pass per channel, and writes JSON, TXT, SRT,
and VTT outputs.

## Simple One-Step Use

For supplied TRM folders, use the simplified wrapper:

```bash
cd /home/user/Documents/github/trmwork
python3 trm_to_text.py nonteamstrm
```

That single command converts the TRM chunks to joined split-channel FLAC and
runs local speech-to-text with `whisper.cpp`. Outputs are written under:

```text
nonteamstrm/stt/
  audio/joined/nonteamstrm_ch01.flac
  audio/joined/nonteamstrm_ch02.flac
  audio/joined/nonteamstrm_ch03.flac
  audio/joined/nonteamstrm_ch04.flac
  transcripts/nonteamstrm_ch01.txt
  merged/nonteamstrm_merged.txt
```

Useful options:

```bash
python3 trm_to_text.py nonteamstrm --overwrite
python3 trm_to_text.py nonteamstrm --allow-empty
python3 trm_to_text.py nonteamstrm --model medium.en --parallel-jobs 2
python3 trm_to_text.py nonteamstrm -o nonteamstrm/stt-large --model large-v3
```

Model aliases are `base.en`, `small.en`, `medium.en`, and `large-v3`. The
wrapper defaults to `small.en`, merged transcript output, split-channel FLAC,
four concurrent channel jobs, and six `whisper.cpp` threads per job. Use
`--allow-empty` when a recording may have silent/unused channels.

## Long Recordings Are Split Into 15-Minute Sections

Any channel longer than 15 minutes is automatically split into sections of at
most 15 minutes before transcription, so no single speech-to-text pass runs on
an unbounded amount of audio. Each section is transcribed separately and its
timestamps are shifted back onto the full-session timeline, so the recombined
per-channel and merged transcripts read continuously.

For a split session the output gains:

```text
WORK_DIR/audio/sections/<name>_chNN_partKK.flac   # <=15 min audio pieces
WORK_DIR/transcripts/sections/<name>_chNN_partKK.*  # per-section transcripts
WORK_DIR/transcripts/<name>_chNN.*                  # recombined per channel
```

Sections carry global timestamps (part 2 starts at 00:15:00, etc.). Sessions of
15 minutes or less are transcribed whole, exactly as before. Change the limit
with `--section-minutes N` (use `0` to disable splitting).

Per-channel transcript files are written as soon as that channel finishes. The
merged transcript and `timing.json` are written after all channels complete.
The raw merged TXT remains timestamped. A separate
`*_merged_postprocessed.txt` file is also written for handoff, with
`[BLANK_AUDIO]` entries removed, adjacent entries from the same channel
combined, and timestamps omitted.

For Windows end users, the drag-and-drop application entry point is:

```text
trm_stt_app.py   (launched by run.bat)
```

Windows setup is now download-based instead of a PyInstaller build. On the
target machine, `setup.bat` runs `setup_deps.py`, which fetches `ffmpeg.exe`,
`ffprobe.exe`, `whisper-cli.exe` (+ DLLs) and a whisper.cpp model into `bin\`
and `models\`. This is the only step that uses the internet; afterwards the
transcriber runs fully offline. Then `run.bat` opens the GUI. See
`WINDOWS_README.md` for the end-user guide.

## Local Whisper Install

This workspace has a local Linux `whisper.cpp` install:

```text
bin/ffmpeg
bin/ffprobe
bin/whisper-cli
models/ggml-base.en.bin
models/ggml-small.en.bin
models/ggml-medium.en.bin
models/ggml-large-v3.bin
vendor/ffmpeg-release-amd64-static.tar.xz
vendor/ffmpeg-7.0.2-amd64-static/
```

The converter and transcriber find these automatically. Runtime dependencies
are kept under this project directory, not under `/tmp`.

## Timing Output

Every transcription run writes:

```text
WORK_DIR/timing.json
```

The console also prints per-channel elapsed time and an ETA after each channel.
Use `--threads N` and `--parallel-jobs N` to keep benchmark runs comparable.
`whisper.cpp` defaults to 4 threads, so high-core-count CPUs can look idle
unless you raise the thread count or run several split channels concurrently.

For a 14900K-class CPU, start with:

```text
--parallel-jobs 4 --threads 6
```

That runs all four channel files at once with six whisper.cpp threads each.
If the machine remains underused, try `--threads 8`. If it becomes sluggish or
runs out of RAM with `large-v3`, reduce `--parallel-jobs` to `2`.

Example with a heavier model:

```bash
cd /home/user/Documents/github/trmwork
python3 ftr_trm_transcribe.py trm/converted-split-flac/joined \
  --audio-only \
  --work-dir trm/stt-medium \
  --engine whisper.cpp \
  --model models/ggml-medium.en.bin \
  --language en \
  --parallel-jobs 4 \
  --threads 6 \
  --merge \
  --overwrite
```

## Benchmark Models

Run all installed models and write one summary CSV/JSON:

```bash
cd /home/user/Documents/github/trmwork
python3 ftr_trm_benchmark_models.py trm/converted-split-flac/joined \
  --work-root trm/benchmarks \
  --parallel-jobs 4 \
  --threads 6 \
  --overwrite
```

Outputs:

```text
trm/benchmarks/benchmark_summary.csv
trm/benchmarks/benchmark_summary.json
trm/benchmarks/base.en/merged/trm_merged.txt
trm/benchmarks/small.en/merged/trm_merged.txt
trm/benchmarks/medium.en/merged/trm_merged.txt
trm/benchmarks/large-v3/merged/trm_merged.txt
```

Give the reviewer the merged TXT files from each model and the CSV summary for
the runtime comparison.

## Set Up The Windows App

On a Windows x64 machine with Python 3 installed, from this folder:

```bat
setup.bat
```

`setup.bat` runs `setup_deps.py`, which downloads (internet used once only):

```text
bin\ffmpeg.exe
bin\ffprobe.exe
bin\whisper-cli.exe   (+ ggml / whisper DLLs)
models\ggml-small.en.bin
```

and writes `.setup_complete.json`. After that the tool is fully offline. Launch
the drag-and-drop GUI with `run.bat`. To pre-stage an air-gapped machine, run
setup on a connected PC and copy the whole folder (including `bin\` and
`models\`) across.

Download a larger model with `setup.bat --model medium.en` (or `large-v3`), or
drop another `ggml-*.bin` into `models\` and select it in the app.
Use `setup.bat --verify-only` to check the install.

## Optional Python STT Dependency

`faster-whisper` is optional. The system Python does not have pip, but a local
virtual environment works:

```bash
cd /home/user/Documents/github/trmwork
python3 -m venv .venv
. .venv/bin/activate
python -m pip install faster-whisper
```

The first `faster-whisper` run may download the selected model.

## Transcribe The TRM Directory

```bash
cd /home/user/Documents/github/trmwork
python ftr_trm_transcribe.py trm \
  --work-dir trm/stt \
  --engine whisper.cpp \
  --language en \
  --merge
```

The script auto-detects the static FFmpeg build documented in the handoff if
`ffmpeg` and `ffprobe` are not on `PATH`.

Expected output layout:

```text
trm/stt/
  audio/joined/trm_ch01.flac
  audio/joined/trm_ch02.flac
  audio/joined/trm_ch03.flac
  audio/joined/trm_ch04.flac
  transcripts/trm_ch01.json
  transcripts/trm_ch01.txt
  transcripts/trm_ch01.srt
  transcripts/trm_ch01.vtt
  merged/trm_merged.json
  merged/trm_merged.txt
  merged/trm_merged.srt
  merged/trm_merged.vtt
```

## Transcribe Already Prepared Audio

The handoff already has joined split-channel FLACs at
`trm/converted-split-flac/joined`. To skip TRM conversion:

```bash
cd /home/user/Documents/github/trmwork
python ftr_trm_transcribe.py trm/converted-split-flac/joined \
  --audio-only \
  --work-dir trm/stt \
  --engine whisper.cpp \
  --language en \
  --merge
```

Use `--overwrite` to replace existing transcript outputs. Use `--allow-empty`
only if a silent channel is expected.
