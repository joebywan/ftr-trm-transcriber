# FTR / TRM Local Converter

`ftr_trm_converter.py` converts For The Record / FTR `.trm` and `.ftr`
recordings with local FFmpeg binaries. It preserves channels by default,
can join sequential chunks, can downmix a listening MP3, and can split each
channel to separate mono files.

## Local sample findings

The samples in `trm/` are RIFF/AVI-like files. Their audio stream format
chunk is `strf` with WAVEFORMATEX codec tag `0x4180`, 4 channels, and
22050 Hz sample rate.

With FFmpeg 7.0.2 static, `ffprobe` reports the stream as:

```text
Audio: ftr ([128]A[0][0] / 0x4180), 22050 Hz, 4 channels
```

For these local files, native FFmpeg `ftr` decoding works. Forced AAC
decoding does not; it fails with `Audio object type 8 is not implemented`.
The CLI defaults to `--decoder auto`, which uses native FTR when detected
and keeps forced AAC as a fallback for other TRM variants.

## Commands

Inspect a header:

```bash
python3 ftr_trm_converter.py inspect trm/FCA-MEL-C2J_20211019-1505_01d7c4fab6807920.trm
```

Convert a directory of chunks and join to one 4-channel WAV:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode preserve --format wav \
  -o trm/converted-wav
```

Convert and join to FLAC while preserving channels:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode preserve --format flac \
  -o trm/converted-flac
```

Create a stereo MP3 listening copy:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode stereo --format mp3 \
  -o trm/converted-mp3
```

Split channels and join each channel separately:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode split --format flac \
  -o trm/converted-split-flac
```

If FFmpeg is not on `PATH`, pass explicit binaries:

```bash
python3 ftr_trm_converter.py convert trm \
  --join --mode preserve --format wav \
  --ffmpeg /path/to/ffmpeg \
  --ffprobe /path/to/ffprobe
```

Use `--overwrite` to replace outputs. Intermediate audio is kept unless
`--cleanup` is explicitly passed.
