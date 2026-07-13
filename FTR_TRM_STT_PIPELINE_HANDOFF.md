# FTR / TRM Speech-to-Text Pipeline Handoff

## Current State

There is already a working local TRM conversion tool:

- Script: `ftr_trm_converter.py`
- Notes: `FTR_TRM_CONVERTER.md`
- Sample TRMs: `trm/*.trm`

The local sample files are RIFF/AVI-like FTR recordings with audio codec tag
`0x4180`, 4 channels, 22050 Hz. FFmpeg 7.0.2 identifies the stream as
`codec=ftr`, and native FFmpeg FTR decoding works. Forced AAC decoding fails
for these particular samples with `Audio object type 8 is not implemented`.

Verified converted outputs already exist:

- `trm/converted-wav/joined/trm.wav`
- `trm/converted-split-flac/joined/trm_ch01.flac`
- `trm/converted-split-flac/joined/trm_ch02.flac`
- `trm/converted-split-flac/joined/trm_ch03.flac`
- `trm/converted-split-flac/joined/trm_ch04.flac`
- `trm/converted-mp3/joined/trm_stereo.mp3`

System FFmpeg was not installed. A static FFmpeg build was downloaded and used
from:

```text
/tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffmpeg
/tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffprobe
```

If `/tmp` has been cleared, install FFmpeg or pass another FFmpeg path to the
converter.

## Goal

Build a local speech-to-text pipeline for FTR/TRM courtroom recordings.

The pipeline should:

1. Convert `.trm` chunks to audio locally.
2. Prefer split-channel transcription for multi-channel courtroom recordings.
3. Run STT over each mono channel file.
4. Emit per-channel transcripts with timestamps.
5. Optionally merge all channel transcripts into one timestamp-sorted session
   transcript with channel labels.
6. Avoid silently downmixing unless explicitly requested.

## Recommended Audio Preparation

Use split-channel FLAC as the primary STT input:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode split --format flac \
  -o trm/for-transcription \
  --ffmpeg /tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffmpeg \
  --ffprobe /tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffprobe
```

Expected outputs:

```text
trm/for-transcription/joined/trm_ch01.flac
trm/for-transcription/joined/trm_ch02.flac
trm/for-transcription/joined/trm_ch03.flac
trm/for-transcription/joined/trm_ch04.flac
```

Why split channels:

- Courtroom recordings often place microphones on separate channels.
- Split channels reduce crosstalk compared with a stereo or mono mix.
- Per-channel output can later be labeled as `channel_1`, `channel_2`, etc.
- Speaker diarization may be less necessary when channels map cleanly to room
  microphones.

## STT Engine Options

Start with a local Whisper-family engine.

Reasonable local choices:

- `faster-whisper`: Python-friendly, fast, supports word timestamps depending
  on settings, good for scripting.
- `whisper.cpp`: simple local CLI, good for CPU-only or quantized model use.

For the first implementation, prefer `faster-whisper` if Python package install
is acceptable. Prefer `whisper.cpp` if the environment should stay CLI-only or
use prebuilt local binaries.

Do not build the first pass around online transcription APIs unless the user
explicitly wants cloud processing. Court audio may be sensitive.

## Proposed New Script

Create a companion script, for example:

```text
ftr_trm_transcribe.py
```

Suggested CLI:

```bash
python3 ftr_trm_transcribe.py trm \
  --work-dir trm/stt \
  --format flac \
  --mode split \
  --engine faster-whisper \
  --model large-v3 \
  --language en \
  --merge \
  --ffmpeg /path/to/ffmpeg \
  --ffprobe /path/to/ffprobe
```

Also support running directly on already prepared audio:

```bash
python3 ftr_trm_transcribe.py trm/for-transcription/joined \
  --audio-only \
  --engine faster-whisper \
  --model large-v3 \
  --merge
```

## Suggested Output Layout

```text
trm/stt/
  audio/
    joined/
      trm_ch01.flac
      trm_ch02.flac
      trm_ch03.flac
      trm_ch04.flac
  transcripts/
    trm_ch01.json
    trm_ch01.txt
    trm_ch01.srt
    trm_ch01.vtt
    trm_ch02.json
    ...
  merged/
    trm_merged.json
    trm_merged.txt
    trm_merged.srt
    trm_merged.vtt
```

JSON should be the canonical machine-readable format. Text/SRT/VTT can be
derived from JSON.

Recommended segment JSON shape:

```json
{
  "source": "trm_ch01.flac",
  "channel": 1,
  "segments": [
    {
      "start": 12.34,
      "end": 18.9,
      "text": "Example transcript text.",
      "confidence": null
    }
  ]
}
```

Merged JSON shape:

```json
{
  "session": "trm",
  "channels": [1, 2, 3, 4],
  "segments": [
    {
      "start": 12.34,
      "end": 18.9,
      "channel": 1,
      "speaker": "channel_1",
      "text": "Example transcript text."
    }
  ]
}
```

## Implementation Notes

Reuse `ftr_trm_converter.py` rather than duplicating TRM decoding logic.
Simplest first version:

1. Shell out to `ftr_trm_converter.py convert ... --mode split --format flac`.
2. Discover `*_chNN.flac` files in the joined output directory.
3. Run STT once per channel file.
4. Write per-channel JSON/TXT/SRT/VTT.
5. Merge all JSON segments by `(start, channel)`.

Keep all intermediate audio by default. Only remove it with an explicit
`--cleanup` flag.

Fail loudly if:

- FFmpeg is missing.
- STT engine binary/package is missing.
- No audio files are produced.
- Any transcript output is missing or zero-byte.
- A channel file has no transcript segments unless `--allow-empty` is passed.

Avoid overwriting existing transcripts unless `--overwrite` is passed.

## Faster-Whisper Sketch

Possible Python flow:

```python
from faster_whisper import WhisperModel

model = WhisperModel("large-v3", device="auto", compute_type="auto")
segments, info = model.transcribe(
    "trm_ch01.flac",
    language="en",
    vad_filter=True,
    word_timestamps=False,
)

rows = []
for segment in segments:
    rows.append({
        "start": float(segment.start),
        "end": float(segment.end),
        "text": segment.text.strip(),
        "confidence": None,
    })
```

Expose knobs for:

- `--model`
- `--language`
- `--device`
- `--compute-type`
- `--vad-filter`
- `--beam-size`
- `--word-timestamps`

## Whisper.cpp Sketch

If using `whisper.cpp`, call the CLI once per channel:

```bash
whisper-cli \
  -m models/ggml-large-v3.bin \
  -f trm_ch01.flac \
  -otxt -osrt -ovtt
```

The script then needs to parse SRT/VTT back into JSON for merging, or request
JSON output if the available binary supports it.

## Merging Strategy

Basic merge:

1. Load all per-channel JSON files.
2. Add `channel` and `speaker="channel_N"` to each segment.
3. Sort by `start`, then `channel`, then `end`.
4. Write merged JSON.
5. Render merged TXT/SRT/VTT.

Merged TXT can use a simple timestamped format:

```text
[00:00:12.340 - 00:00:18.900] channel_1: Example transcript text.
```

For SRT/VTT, include the channel label in the cue text.

## Accuracy Notes

For courtroom audio, expect these issues:

- Overlapping speakers across channels.
- Low-volume channels.
- Room noise and HVAC noise.
- Proper nouns, case names, and legal citations.
- Channels that contain mostly silence.

Useful future enhancements:

- Per-channel gain normalization before STT.
- VAD/silence trimming per channel.
- Domain vocabulary prompt support.
- Optional diarization after downmix, only as a secondary pass.
- Speaker/channel naming config, for example `--channel-name 1=Judge`.

## First Acceptance Test

A good first test is the existing local sample set:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode split --format flac \
  -o trm/stt/audio \
  --ffmpeg /tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffmpeg \
  --ffprobe /tmp/ffmpeg-static/ffmpeg-7.0.2-amd64-static/ffprobe
```

Then transcribe:

```bash
python3 ftr_trm_transcribe.py trm/stt/audio/joined \
  --audio-only \
  --engine faster-whisper \
  --model large-v3 \
  --merge \
  -o trm/stt/transcripts
```

Success criteria:

- All 4 channel FLAC files are transcribed.
- Each channel has JSON and TXT output.
- Merged JSON and TXT are produced.
- Segment timestamps are preserved.
- The merged transcript labels every segment with its channel.
- No downmixing happens unless requested.
