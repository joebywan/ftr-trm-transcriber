# FTR / TRM Transcriber

Turn For-The-Record `.trm` / `.ftr` court recordings into text on a Windows
PC. Transcription runs on your own computer; after a one-time setup it works
without internet.

## Getting started

1. [Download FTR-TRM-Transcriber.zip](https://github.com/joebywan/ftr-trm-transcriber/releases/latest/download/FTR-TRM-Transcriber.zip), right-click it, choose
   **Extract All...**, then **Extract**. Use the extracted folder from now on.
2. Install [Python 3](https://www.python.org/downloads/windows/) once. On the
   first installer screen, tick **Add python.exe to PATH**.
3. Double-click **`setup.bat`**. It downloads the speech engine and model
   (internet needed this once).
4. Double-click **`run.bat`** to open the transcriber. Drop in a folder of
   `.trm` files, click **Transcribe**, then **Open output folder**.

The [Windows guide](WINDOWS_README.md) covers everything step by step: where
transcripts go, choosing a more accurate model, long recordings, and what to
do if something goes wrong.

## Updating

When a new version is out, the transcriber tells you when it opens and can
install it for you; just click **Yes**.

**If your transcriber folder has no `update.bat` file**, your copy can't
update itself yet. Update it by hand once:
[Updating a copy without update.bat](WINDOWS_README.md#updating-a-copy-without-updatebat).
After that, it updates itself.

## Getting help

If a transcription fails, send the **`run.log`** file from the `stt` folder
inside the folder you transcribed. It records everything the transcriber did.
