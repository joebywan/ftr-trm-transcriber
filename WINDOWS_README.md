# FTR / TRM Transcriber - Windows Guide

Turn For-The-Record `.trm` court recordings into text on a Windows PC.
Everything runs **locally**. The internet is used **once**, during setup, to
download the speech engine. After that the tool works fully offline, so
recordings never leave the machine.

---

## What you need

- A Windows 10 or 11 (64-bit) computer.
- **Python 3** installed once. Get it from
  <https://www.python.org/downloads/windows/> and, on the first installer
  screen, tick **"Add python.exe to PATH"**.
- An internet connection **for setup only**.

---

## First-time setup (once, needs internet)

1. Double-click **`setup.bat`**.
2. Leave it running. It downloads and installs, next to these files:
   - `bin\ffmpeg.exe`, `bin\ffprobe.exe` - audio conversion
   - `bin\whisper-cli.exe` (+ engine DLLs) - speech-to-text
   - `models\ggml-small.en.bin` - the speech model (~465 MB)
3. When it says **"Setup complete"**, you are done. You can now disconnect
   from the internet permanently if you like.

Setup is safe to re-run; it skips anything already downloaded. To confirm the
install at any time, run `setup.bat --verify-only`.

Want a more accurate (but slower) model? Run one of:

```
setup.bat --model medium.en
setup.bat --model large-v3
```

They download alongside the default and appear in the app's Model list.

---

## Everyday use (offline)

1. Double-click **`run.bat`**. The **FTR / TRM Transcriber** window opens.
2. **Drop the folder** of `.trm` files (as delivered by the distributor) onto
   the window - or click the box to browse to it.
3. Pick a **Model** (defaults to `small.en`).
4. Click **Transcribe**. Progress appears in the log.
5. When it finishes, click **Open output folder**.

### Where the transcripts go

Inside the folder you selected, under `stt\`:

```
<your-folder>\stt\
  merged\<name>_merged.txt                 <- full session transcript
  merged\<name>_merged_postprocessed.txt   <- cleaned, no timestamps/blanks
  transcripts\<name>_ch01.txt ...          <- one file per channel
  audio\joined\<name>_ch01.flac ...        <- the converted audio
```

The **merged** transcript labels every line with its channel
(`channel_1`, `channel_2`, ...), which usually maps to a courtroom microphone.

### If something goes wrong

Every run is also recorded in **`stt\run.log`** inside the folder you
selected. If a transcription fails, please send that `run.log` file (no need
to photograph the screen).

### Long recordings

Anything longer than 15 minutes is automatically split into 15-minute
sections. You get a separate transcript for each block (under
`transcripts\sections\`, e.g. `..._ch01_part02.txt` covering 15:00-30:00) plus
the recombined per-channel and merged transcripts. Timestamps stay correct
across the whole session.

---

## Tips

- **Speed vs. accuracy:** `small.en` is fast; `medium.en` and `large-v3` are
  more accurate but slower and use more memory. Download extras with
  `setup.bat --model ...`.
- **Advanced box:** "Parallel channels" and "Threads per channel" tune CPU use.
  The defaults (4 / 6) suit a typical modern desktop. Lower "Parallel channels"
  to 2 if the machine runs low on memory with `large-v3`.
- **No window on double-click?** Make sure Python is installed and on PATH
  (re-run `setup.bat`, which explains this).
- **Command line still works:** `python trm_to_text.py <folder>` does the same
  job without the window.

---

## Privacy

- Only `setup.bat` / `setup_deps.py` ever use the network.
- The transcriber (`run.bat`, `trm_stt_app.py`, `trm_to_text.py`) makes **no
  network calls** - all processing is on-device with the downloaded model.
- Safe to run on an air-gapped machine after setup: copy the whole folder
  (including `bin\` and `models\`) across once setup has completed elsewhere.
