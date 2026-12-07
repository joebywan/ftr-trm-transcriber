# FTR / TRM Transcriber - Windows Guide

Turn For-The-Record `.trm` court recordings into text on a Windows PC.
Everything runs **locally**, so recordings never leave the machine. Setup
needs the internet to download the speech engine; after that, transcribing
works without an internet connection.

---

## What you need

- A Windows 10 or 11 (64-bit) computer.
- **Python 3** installed once. Get it from
  <https://www.python.org/downloads/windows/> and, on the first installer
  screen, tick **"Add python.exe to PATH"**.
- An internet connection for setup and for updates.

---

## First-time setup (once, needs internet)

1. Download the transcriber:
   <https://github.com/joebywan/ftr-trm-transcriber/releases/latest/download/FTR-TRM-Transcriber.zip>
2. Right-click the downloaded **`FTR-TRM-Transcriber.zip`**, choose
   **Extract All...**, pick where to keep it (for example your Documents
   folder), then click **Extract**. Windows opens the extracted
   **`FTR-TRM-Transcriber`** folder: this is your transcriber folder. Use it
   from now on (not the zip).
3. In that folder, double-click **`setup.bat`**.
4. Leave it running. It downloads and installs, next to these files:
   - `bin\ffmpeg.exe`, `bin\ffprobe.exe` - audio conversion
   - `bin\whisper-cli.exe` (+ engine DLLs) - speech-to-text
   - `models\ggml-small.en.bin` - the speech model (~465 MB)
5. When it says **"Setup complete"**, you are done. You can now disconnect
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

## Updating

Updating needs internet. It keeps your speech engine, models and settings, so
nothing large is downloaded again.

**First, check your transcriber folder** (the one containing `run.bat`):

- **No `update.bat` in it?** Your copy can't update itself yet. Follow
  [Updating a copy without update.bat](#updating-a-copy-without-updatebat)
  below, once. After that, it updates itself.
- **`update.bat` is there?** Use [From the app](#from-the-app) or
  [With update.bat](#with-updatebat).

### Updating a copy without update.bat

1. Close the transcriber window.
2. Download the latest version:
   <https://github.com/joebywan/ftr-trm-transcriber/releases/latest/download/FTR-TRM-Transcriber.zip>
3. Right-click the downloaded **`FTR-TRM-Transcriber.zip`**, choose
   **Extract All...**, then **Extract**. Windows opens the extracted folder.
4. In that folder, select everything (**Ctrl+A**) and copy it (**Ctrl+C**).
5. Open your existing transcriber folder (the one containing `run.bat`) and
   paste (**Ctrl+V**). When Windows asks, choose
   **Replace the files in the destination**.
6. Double-click **`setup.bat`** to fetch anything the new version needs, then
   use **`run.bat`** as usual.

Paste into your **existing** folder. Don't run the new copy from a separate
folder: it would have to download the speech engine and model (~465 MB)
again.

### From the app

When a newer version is published, the transcriber shows an
**"Update available"** message when it opens.

1. Click **Yes**.
2. The update downloads and installs; progress shows in the log. (It waits
   if a transcription is running, and offers the update again next time.)
3. When it says **"Update installed"**, click **OK**. The transcriber closes
   and reopens on the new version.

Click **No** to skip; you'll be asked again the next time it opens. If the
update can't finish (for example, no internet), it says so and the current
version keeps working.

Some copies that have `update.bat` show an older message instead, asking you
to close the window and double-click `update.bat`. Do that: it installs the
version that updates itself.

### With update.bat

To update at any time without opening the app:

1. Close the transcriber window.
2. Double-click **`update.bat`**.
3. It shows the version it found and asks *"Install it now?"*. Press **Enter**.
4. Wait for **"Update complete"**, press any key, then double-click
   **`run.bat`** as usual.

If it says you already have the latest version, there is nothing to do. If the
download fails, nothing in the folder has been changed; just try again later.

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
