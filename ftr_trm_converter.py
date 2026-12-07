#!/usr/bin/env python3
"""
Local converter and inspector for For The Record / FTR .TRM recordings.

The practical conversion path is intentionally conservative: many observed
TRM files are RIFF/AVI containers whose audio stream uses WAVEFORMATEX tag
0x4180. Modern FFmpeg builds may expose this as codec "ftr" and decode it
natively. Older workflows for some TRM variants force FFmpeg's AAC decoder
for the input:

    ffmpeg -acodec aac -i input.trm ...

This tool tries native FTR first when FFprobe reports it, keeps forced AAC
available as a fallback, and preserves channel layouts by default.
It does not implement an FTR decoder and does not bypass sealed, encrypted,
protected, or truncated recordings.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence


LOG = logging.getLogger("ftr-trm")
TRM_SUFFIXES = {".trm", ".ftr"}
DecoderChoice = tuple[str, list[str]]


class ConverterError(RuntimeError):
    """Expected CLI failure with a user-facing message."""


@dataclass
class CommandResult:
    args: list[str]
    returncode: int
    stdout: str
    stderr: str


@dataclass
class WaveFormatInfo:
    chunk_id: str
    offset: int
    size: int
    codec_tag: int
    channels: int | None = None
    sample_rate: int | None = None
    avg_bytes_per_sec: int | None = None
    block_align: int | None = None
    bits_per_sample: int | None = None
    extra_size: int | None = None


@dataclass
class HeaderSummary:
    path: Path
    file_size: int
    is_riff: bool = False
    riff_form: str | None = None
    riff_declared_size: int | None = None
    wave_formats: list[WaveFormatInfo] = field(default_factory=list)
    found_4180_offsets: list[int] = field(default_factory=list)
    truncated: bool = False


@dataclass
class ProbeResult:
    path: Path
    status: str
    channels: int | None = None
    sample_rate: int | None = None
    codec_name: str | None = None
    codec_tag_string: str | None = None
    codec_tag: str | None = None
    message: str | None = None


# Windows STATUS_CONTROL_C_EXIT (0xC000013A) as unsigned and signed exit codes.
CONSOLE_INTERRUPT_EXIT_CODES = (3221225786, -1073741510)


def isolated_subprocess_kwargs() -> dict:
    """Keep external tools from receiving the parent's console control events.

    On Windows, CREATE_NO_WINDOW gives the child its own hidden console (so a
    close/Ctrl event on the parent's console does not reach it) and
    CREATE_NEW_PROCESS_GROUP blocks Ctrl+C.
    """
    kwargs: dict = {"stdin": subprocess.DEVNULL}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    return kwargs


def describe_exit_code(label: str, returncode: int) -> str:
    if returncode in CONSOLE_INTERRUPT_EXIT_CODES:
        return (
            f"{label} was interrupted by a Windows console close/Ctrl+C signal "
            f"(exit code {returncode}); this is not a bad file"
        )
    return f"{label} failed with exit code {returncode}"


def clean_stream(text: str) -> str:
    """Normalize FFmpeg carriage-return progress into readable lines."""
    lines: list[str] = []
    previous = None
    for raw_line in text.replace("\r", "\n").splitlines():
        line = raw_line.rstrip()
        if not line:
            continue
        if line == previous:
            continue
        previous = line
        lines.append(line)
    return "\n".join(lines)


def indent_text(text: str, prefix: str = "  ") -> str:
    text = clean_stream(text)
    if not text:
        return ""
    return "\n".join(prefix + line for line in text.splitlines())


def run_command(
    args: Sequence[str],
    *,
    label: str,
    check: bool = True,
    log_output: bool = True,
) -> CommandResult:
    LOG.info("running %s: %s", label, shlex.join(str(a) for a in args))
    try:
        completed = subprocess.run(
            [str(a) for a in args],
            check=False,
            capture_output=True,
            text=True,
            **isolated_subprocess_kwargs(),
        )
    except FileNotFoundError as exc:
        raise ConverterError(f"{label} executable not found: {args[0]}") from exc

    result = CommandResult(
        args=[str(a) for a in args],
        returncode=completed.returncode,
        stdout=completed.stdout,
        stderr=completed.stderr,
    )

    if log_output and result.stdout:
        LOG.info("%s stdout:\n%s", label, indent_text(result.stdout))
    if log_output and result.stderr:
        LOG.info("%s stderr:\n%s", label, indent_text(result.stderr))

    if check and result.returncode != 0:
        raise ConverterError(describe_exit_code(label, result.returncode))
    return result


def resolve_executable(value: str, display_name: str) -> str:
    if os.sep in value or (os.altsep and os.altsep in value):
        path = Path(value)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise ConverterError(f"{display_name} is not executable: {value}")

    names = [value]
    if os.name == "nt" and not value.lower().endswith(".exe"):
        names.append(f"{value}.exe")

    base_dirs = [Path(__file__).resolve().parent]
    if getattr(sys, "frozen", False):
        base_dirs.insert(0, Path(sys.executable).resolve().parent)
    for base_dir in base_dirs:
        for name in names:
            for candidate in (base_dir / name, base_dir / "bin" / name):
                if candidate.is_file() and os.access(candidate, os.X_OK):
                    return str(candidate)

    resolved = shutil.which(value)
    if resolved:
        return resolved
    raise ConverterError(
        f"{display_name} was not found on PATH. Install FFmpeg or pass --{display_name} /path/to/{display_name}."
    )


def discover_inputs(input_path: Path) -> list[Path]:
    if input_path.is_file():
        if input_path.suffix.lower() not in TRM_SUFFIXES:
            raise ConverterError(f"input file does not look like .trm/.ftr: {input_path}")
        return [input_path]

    if not input_path.is_dir():
        raise ConverterError(f"input path does not exist: {input_path}")

    files = [
        path
        for path in input_path.iterdir()
        if path.is_file() and path.suffix.lower() in TRM_SUFFIXES
    ]
    files.sort(key=lambda path: path.name)
    if not files:
        raise ConverterError(f"no .trm/.ftr files found in directory: {input_path}")
    return files


def default_output_dir(input_path: Path) -> Path:
    if input_path.is_dir():
        return input_path / "converted"
    return input_path.parent / f"{input_path.stem}_converted"


def safe_chunk_stem(index: int, path: Path, suffix: str = "") -> str:
    return f"{index:03d}_{path.stem}{suffix}"


def codec_args(fmt: str, mp3_bitrate: str) -> list[str]:
    if fmt == "wav":
        return ["-c:a", "pcm_s16le"]
    if fmt == "flac":
        return ["-c:a", "flac"]
    if fmt == "mp3":
        return ["-ac", "2", "-c:a", "libmp3lame", "-b:a", mp3_bitrate]
    raise ConverterError(f"unsupported audio format: {fmt}")


def overwrite_args(overwrite: bool) -> list[str]:
    return ["-y"] if overwrite else ["-n"]


def ensure_no_existing(paths: Iterable[Path], overwrite: bool) -> None:
    if overwrite:
        return
    existing = [path for path in paths if path.exists()]
    if existing:
        formatted = "\n".join(f"  {path}" for path in existing[:20])
        extra = "" if len(existing) <= 20 else f"\n  ... and {len(existing) - 20} more"
        raise ConverterError(
            "refusing to overwrite existing output(s); pass --overwrite to replace:\n"
            f"{formatted}{extra}"
        )


def verify_outputs(paths: Iterable[Path], context: str) -> None:
    bad: list[Path] = []
    for path in paths:
        if not path.exists() or path.stat().st_size == 0:
            bad.append(path)
    if bad:
        formatted = "\n".join(f"  {path}" for path in bad)
        raise ConverterError(f"{context} produced missing or zero-byte output(s):\n{formatted}")


def ffprobe_audio_stream(ffprobe: str, path: Path, *, log_output: bool) -> tuple[dict, CommandResult] | tuple[None, CommandResult]:
    cmd = [
        ffprobe,
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_streams",
        "-select_streams",
        "a:0",
        str(path),
    ]
    result = run_command(cmd, label="ffprobe", check=False, log_output=log_output)
    if result.returncode != 0:
        return None, result
    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError:
        return None, result
    streams = payload.get("streams") or []
    if not streams:
        return None, result
    return streams[0], result


def stream_to_probe(path: Path, status: str, stream: dict, message: str | None = None) -> ProbeResult:
    channels = stream.get("channels")
    sample_rate = stream.get("sample_rate")
    return ProbeResult(
        path=path,
        status=status,
        channels=int(channels) if channels not in (None, "") else None,
        sample_rate=int(sample_rate) if sample_rate not in (None, "") else None,
        codec_name=stream.get("codec_name"),
        codec_tag_string=stream.get("codec_tag_string"),
        codec_tag=stream.get("codec_tag"),
        message=message,
    )


def fallback_probe_decoder_choices(decoder: str) -> list[DecoderChoice]:
    if decoder == "native":
        return [("native", [])]
    if decoder == "aac":
        return [("forced-aac", ["-acodec", "aac"])]
    if decoder == "ftr":
        return [("forced-ftr", ["-acodec", "ftr"])]
    return [
        ("native", []),
        ("forced-aac", ["-acodec", "aac"]),
        ("forced-ftr", ["-acodec", "ftr"]),
    ]


def conversion_decoder_choices(probe: ProbeResult, decoder: str) -> list[DecoderChoice]:
    if decoder == "native":
        return [("native", [])]
    if decoder == "aac":
        return [("forced-aac", ["-acodec", "aac"])]
    if decoder == "ftr":
        return [("forced-ftr", ["-acodec", "ftr"])]

    if probe.codec_name == "ftr":
        return [
            ("native-ftr", []),
            ("forced-ftr", ["-acodec", "ftr"]),
            ("forced-aac", ["-acodec", "aac"]),
        ]
    if probe.codec_tag == "0x4180" or probe.codec_tag_string:
        return [
            ("forced-aac", ["-acodec", "aac"]),
            ("native", []),
            ("forced-ftr", ["-acodec", "ftr"]),
        ]
    return [
        ("native", []),
        ("forced-aac", ["-acodec", "aac"]),
        ("forced-ftr", ["-acodec", "ftr"]),
    ]


def remove_partial_outputs(paths: Iterable[Path]) -> None:
    for path in paths:
        try:
            if path.exists():
                path.unlink()
                LOG.info("removed partial output after failed decode: %s", path)
        except FileNotFoundError:
            pass


def probe_audio(
    source: Path,
    *,
    ffmpeg: str,
    ffprobe: str,
    decoder: str,
    probe_seconds: int,
    temp_dir: Path,
    log_output: bool,
) -> ProbeResult:
    stream, source_probe = ffprobe_audio_stream(ffprobe, source, log_output=log_output)
    if stream is not None:
        return stream_to_probe(source, "ffprobe", stream)

    with tempfile.TemporaryDirectory(prefix="probe_", dir=temp_dir) as tmp:
        probe_wav = Path(tmp) / "probe.wav"
        decode_errors: list[str] = []
        successful_label: str | None = None
        for label, decoder_args in fallback_probe_decoder_choices(decoder):
            remove_partial_outputs([probe_wav])
            decode_cmd = [
                ffmpeg,
                "-hide_banner",
                "-nostdin",
                "-y",
                *decoder_args,
                "-i",
                str(source),
                "-t",
                str(probe_seconds),
                "-vn",
                "-c:a",
                "pcm_s16le",
                str(probe_wav),
            ]
            decode_result = run_command(
                decode_cmd,
                label=f"ffmpeg probe decode ({label})",
                check=False,
                log_output=True,
            )
            if decode_result.returncode == 0 and probe_wav.exists() and probe_wav.stat().st_size > 0:
                successful_label = label
                break
            decode_error = clean_stream(decode_result.stderr) or "ffmpeg produced no probe audio"
            decode_errors.append(f"{label}: {decode_error}")

        if successful_label is None:
            header = inspect_header_summary(source)
            diagnosis = diagnose_decode_failure(header)
            source_error = clean_stream(source_probe.stderr) or "ffprobe found no audio stream"
            joined_errors = " | ".join(decode_errors)
            return ProbeResult(
                path=source,
                status="decode_failed",
                message=(
                    f"ffprobe could not identify a usable audio stream ({source_error}); "
                    f"probe decode failed ({joined_errors}). {diagnosis}"
                ),
            )

        stream, decoded_probe = ffprobe_audio_stream(ffprobe, probe_wav, log_output=log_output)
        if stream is None:
            return ProbeResult(
                path=source,
                status="fallback_probe_failed",
                message=(
                    "ffprobe could not identify the source, FFmpeg forced-AAC produced a probe WAV, "
                    "but ffprobe could not read that probe WAV."
                ),
            )
        return stream_to_probe(
            source,
            f"ffmpeg_{successful_label}",
            stream,
            message=f"ffprobe could not probe source, but FFmpeg probe decode succeeded with {successful_label}",
        )


def log_probe_result(probe: ProbeResult) -> None:
    if probe.status in {"decode_failed", "fallback_probe_failed"}:
        LOG.error("%s: %s: %s", probe.path.name, probe.status, probe.message)
        return

    fields = [
        f"status={probe.status}",
        f"channels={probe.channels if probe.channels is not None else 'unknown'}",
        f"sample_rate={probe.sample_rate if probe.sample_rate is not None else 'unknown'}",
    ]
    if probe.codec_name:
        fields.append(f"codec={probe.codec_name}")
    if probe.codec_tag:
        fields.append(f"codec_tag={probe.codec_tag}")
    if probe.codec_tag_string:
        fields.append(f"codec_tag_string={probe.codec_tag_string}")
    if probe.message:
        fields.append(probe.message)
    LOG.info("%s probe: %s", probe.path.name, ", ".join(fields))


def make_split_filter(channels: int) -> str:
    if channels <= 0:
        raise ConverterError(f"invalid channel count for split: {channels}")
    if channels == 1:
        return "[0:a]pan=mono|c0=c0[ch0]"

    split_labels = "".join(f"[sp{i}]" for i in range(channels))
    parts = [f"[0:a]asplit={channels}{split_labels}"]
    for i in range(channels):
        parts.append(f"[sp{i}]pan=mono|c0=c{i}[ch{i}]")
    return ";".join(parts)


def convert_preserve_or_stereo(
    source: Path,
    output: Path,
    *,
    mode: str,
    fmt: str,
    decoder_choices: Sequence[DecoderChoice],
    ffmpeg: str,
    overwrite: bool,
    mp3_bitrate: str,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    ensure_no_existing([output], overwrite)
    errors: list[str] = []
    for decoder_label, decoder_args in decoder_choices:
        remove_partial_outputs([output])
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            *overwrite_args(overwrite),
            *decoder_args,
            "-i",
            str(source),
            "-vn",
        ]
        if mode == "stereo":
            cmd.extend(["-ac", "2"])
        cmd.extend(codec_args(fmt, mp3_bitrate))
        cmd.append(str(output))
        result = run_command(cmd, label=f"ffmpeg convert ({decoder_label})", check=False)
        if result.returncode == 0:
            verify_outputs([output], f"ffmpeg convert ({decoder_label})")
            LOG.info("%s decoded with %s", source.name, decoder_label)
            return
        errors.append(f"{decoder_label}: {clean_stream(result.stderr) or 'no stderr'}")

    remove_partial_outputs([output])
    raise ConverterError(
        f"all decoder strategies failed while converting {source.name}:\n"
        + "\n".join(f"  {error}" for error in errors)
    )


def convert_split(
    source: Path,
    outputs: Sequence[Path],
    *,
    channels: int,
    fmt: str,
    decoder_choices: Sequence[DecoderChoice],
    ffmpeg: str,
    overwrite: bool,
    mp3_bitrate: str,
) -> None:
    for output in outputs:
        output.parent.mkdir(parents=True, exist_ok=True)
    ensure_no_existing(outputs, overwrite)

    errors: list[str] = []
    for decoder_label, decoder_args in decoder_choices:
        remove_partial_outputs(outputs)
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            *overwrite_args(overwrite),
            *decoder_args,
            "-i",
            str(source),
            "-filter_complex",
            make_split_filter(channels),
        ]
        for i, output in enumerate(outputs):
            cmd.extend(["-map", f"[ch{i}]", *codec_args(fmt, mp3_bitrate), str(output)])
        result = run_command(cmd, label=f"ffmpeg split ({decoder_label})", check=False)
        if result.returncode == 0:
            verify_outputs(outputs, f"ffmpeg split ({decoder_label})")
            LOG.info("%s decoded with %s", source.name, decoder_label)
            return
        errors.append(f"{decoder_label}: {clean_stream(result.stderr) or 'no stderr'}")

    remove_partial_outputs(outputs)
    raise ConverterError(
        f"all decoder strategies failed while splitting {source.name}:\n"
        + "\n".join(f"  {error}" for error in errors)
    )


def concat_escape(path: Path) -> str:
    return str(path.resolve()).replace("'", "'\\''")


def concat_files(
    inputs: Sequence[Path],
    output: Path,
    *,
    fmt: str,
    ffmpeg: str,
    overwrite: bool,
    mp3_bitrate: str,
    temp_dir: Path,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    ensure_no_existing([output], overwrite)
    verify_outputs(inputs, "concat input check")

    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix="concat_",
        suffix=".txt",
        dir=temp_dir,
        delete=False,
    ) as list_file:
        list_path = Path(list_file.name)
        for item in inputs:
            list_file.write(f"file '{concat_escape(item)}'\n")

    try:
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-nostdin",
            *overwrite_args(overwrite),
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(list_path),
            "-vn",
            *codec_args(fmt, mp3_bitrate),
            str(output),
        ]
        run_command(cmd, label="ffmpeg concat")
        verify_outputs([output], "ffmpeg concat")
    finally:
        try:
            list_path.unlink()
        except FileNotFoundError:
            pass


def transcode_file(
    source: Path,
    output: Path,
    *,
    fmt: str,
    ffmpeg: str,
    overwrite: bool,
    mp3_bitrate: str,
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    ensure_no_existing([output], overwrite)
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        *overwrite_args(overwrite),
        "-i",
        str(source),
        "-vn",
        *codec_args(fmt, mp3_bitrate),
        str(output),
    ]
    run_command(cmd, label="ffmpeg transcode")
    verify_outputs([output], "ffmpeg transcode")


def inspect_header_summary(path: Path, *, max_chunks: int = 10_000) -> HeaderSummary:
    summary = HeaderSummary(path=path, file_size=path.stat().st_size)
    emit: Callable[[str], None] | None = None
    parse_riff(path, summary=summary, emit=emit, max_chunks=max_chunks)
    scan_4180_offsets(path, summary)
    return summary


def parse_waveformatex(payload: bytes, chunk_id: str, offset: int, size: int) -> WaveFormatInfo | None:
    if len(payload) < 2:
        return None
    info = WaveFormatInfo(
        chunk_id=chunk_id,
        offset=offset,
        size=size,
        codec_tag=struct.unpack_from("<H", payload, 0)[0],
    )
    if len(payload) >= 16:
        info.channels = struct.unpack_from("<H", payload, 2)[0]
        info.sample_rate = struct.unpack_from("<I", payload, 4)[0]
        info.avg_bytes_per_sec = struct.unpack_from("<I", payload, 8)[0]
        info.block_align = struct.unpack_from("<H", payload, 12)[0]
        info.bits_per_sample = struct.unpack_from("<H", payload, 14)[0]
    if len(payload) >= 18:
        info.extra_size = struct.unpack_from("<H", payload, 16)[0]
    return info


def parse_riff(
    path: Path,
    *,
    summary: HeaderSummary,
    emit: Callable[[str], None] | None,
    max_chunks: int,
) -> None:
    state = {"count": 0, "stopped": False}

    def say(line: str) -> None:
        if emit is not None:
            emit(line)

    with path.open("rb") as handle:
        header = handle.read(12)
        say(f"magic: {header!r}")
        if len(header) < 12 or header[:4] != b"RIFF":
            say("Not RIFF at byte 0")
            return

        summary.is_riff = True
        summary.riff_declared_size = struct.unpack_from("<I", header, 4)[0]
        summary.riff_form = header[8:12].decode("latin1", errors="replace")
        riff_end = min(summary.file_size, 8 + summary.riff_declared_size)
        if riff_end < 8 + summary.riff_declared_size:
            summary.truncated = True
        say(
            f"RIFF form={summary.riff_form!r} declared_size={summary.riff_declared_size} "
            f"file_size={summary.file_size}"
        )

        def parse_chunks(start: int, end: int, depth: int) -> None:
            offset = start
            indent = "  " * depth
            while offset + 8 <= end and state["count"] < max_chunks:
                handle.seek(offset)
                chunk_header = handle.read(8)
                if len(chunk_header) < 8:
                    summary.truncated = True
                    return

                chunk_id_bytes = chunk_header[:4]
                chunk_id = chunk_id_bytes.decode("latin1", errors="replace")
                chunk_size = struct.unpack_from("<I", chunk_header, 4)[0]
                payload_start = offset + 8
                payload_end = payload_start + chunk_size
                padded_end = payload_end + (chunk_size % 2)
                state["count"] += 1

                if payload_end > summary.file_size:
                    summary.truncated = True
                    say(
                        f"{indent}0x{offset:08x} {chunk_id!r} size={chunk_size} "
                        f"(extends beyond EOF)"
                    )
                    return

                if chunk_id == "LIST" and chunk_size >= 4:
                    handle.seek(payload_start)
                    list_type = handle.read(4).decode("latin1", errors="replace")
                    say(f"{indent}0x{offset:08x} LIST size={chunk_size} type={list_type!r}")
                    parse_chunks(payload_start + 4, payload_end, depth + 1)
                else:
                    say(f"{indent}0x{offset:08x} {chunk_id!r} size={chunk_size}")
                    if chunk_id in {"fmt ", "strf"} and chunk_size >= 2:
                        handle.seek(payload_start)
                        payload = handle.read(min(chunk_size, 64))
                        info = parse_waveformatex(payload, chunk_id, offset, chunk_size)
                        if info is not None:
                            summary.wave_formats.append(info)
                            say(format_wave_info(info, indent + "  "))

                offset = padded_end

            if state["count"] >= max_chunks and not state["stopped"]:
                state["stopped"] = True
                say(f"{indent}... stopped after --max-chunks={max_chunks}")

        parse_chunks(12, riff_end, 0)


def format_wave_info(info: WaveFormatInfo, indent: str = "") -> str:
    fields = [f"codec_tag=0x{info.codec_tag:04x}"]
    if info.channels is not None:
        fields.append(f"channels={info.channels}")
    if info.sample_rate is not None:
        fields.append(f"sample_rate={info.sample_rate}")
    if info.avg_bytes_per_sec is not None:
        fields.append(f"avg_bytes_per_sec={info.avg_bytes_per_sec}")
    if info.block_align is not None:
        fields.append(f"block_align={info.block_align}")
    if info.bits_per_sample is not None:
        fields.append(f"bits_per_sample={info.bits_per_sample}")
    if info.extra_size is not None:
        fields.append(f"extra_size={info.extra_size}")
    return f"{indent}WAVEFORMATEX-like: " + ", ".join(fields)


def scan_4180_offsets(path: Path, summary: HeaderSummary, *, max_offsets: int = 20) -> None:
    pattern = b"\x80\x41"
    overlap = len(pattern) - 1
    offset = 0
    carry = b""
    with path.open("rb") as handle:
        while len(summary.found_4180_offsets) < max_offsets:
            block = handle.read(1024 * 1024)
            if not block:
                break
            data = carry + block
            start = 0
            while len(summary.found_4180_offsets) < max_offsets:
                found = data.find(pattern, start)
                if found < 0:
                    break
                absolute = offset - len(carry) + found
                summary.found_4180_offsets.append(absolute)
                start = found + 1
            carry = data[-overlap:] if overlap else b""
            offset += len(block)


def diagnose_decode_failure(header: HeaderSummary) -> str:
    has_4180 = any(info.codec_tag == 0x4180 for info in header.wave_formats)
    if not header.is_riff:
        return "The file is not RIFF at byte 0, so it is not the common RIFF/AVI FTR TRM variant."
    if header.truncated:
        return "The RIFF structure appears truncated."
    if header.riff_form != "AVI ":
        return f"The RIFF form is {header.riff_form!r}, not the common AVI form."
    if not has_4180:
        return "No WAVEFORMATEX codec tag 0x4180 was found in fmt/strf chunks."
    return (
        "The file looks like the common RIFF/AVI FTR TRM variant with codec tag 0x4180; "
        "try FFmpeg native FTR decoding when available, with forced AAC as a compatibility path "
        "for other variants. If both fail, it may be sealed/encrypted/protected, truncated, "
        "or a different FTR variant."
    )


def inspect_command(args: argparse.Namespace) -> int:
    path = Path(args.input)
    if not path.exists():
        raise ConverterError(f"input path does not exist: {path}")

    summary = HeaderSummary(path=path, file_size=path.stat().st_size)
    parse_riff(path, summary=summary, emit=print, max_chunks=args.max_chunks)
    scan_4180_offsets(path, summary)

    if summary.found_4180_offsets:
        offsets = ", ".join(f"0x{offset:08x}" for offset in summary.found_4180_offsets)
        print(f"raw little-endian 0x4180 byte pattern offsets: {offsets}")
    else:
        print("raw little-endian 0x4180 byte pattern offsets: none found")

    print(f"diagnosis: {diagnose_decode_failure(summary)}")
    return 0


def session_name_for(input_path: Path, args: argparse.Namespace) -> str:
    if args.session_name:
        return args.session_name
    if input_path.is_dir():
        return input_path.name
    return input_path.stem


def cleanup_intermediates(paths: Iterable[Path], final_outputs: Iterable[Path]) -> None:
    final_set = {path.resolve() for path in final_outputs if path.exists()}
    for path in paths:
        resolved = path.resolve()
        if resolved in final_set:
            continue
        try:
            path.unlink()
            LOG.info("removed intermediate: %s", path)
        except FileNotFoundError:
            pass


def convert_command(args: argparse.Namespace) -> int:
    if args.format == "mp3" and args.mode != "stereo":
        raise ConverterError("MP3 output is only allowed with --mode stereo for downmixed listening copies.")
    if args.mode == "split" and args.format == "mp3":
        raise ConverterError("split-channel output must use --format wav or --format flac.")

    ffmpeg = resolve_executable(args.ffmpeg, "ffmpeg")
    ffprobe = resolve_executable(args.ffprobe, "ffprobe")

    input_path = Path(args.input)
    inputs = discover_inputs(input_path)
    output_dir = Path(args.output_dir) if args.output_dir else default_output_dir(input_path)
    output_dir.mkdir(parents=True, exist_ok=True)
    intermediate_dir = output_dir / "intermediates"
    joined_dir = output_dir / "joined"
    final_dir = output_dir / "outputs"
    temp_dir = output_dir / ".tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)

    intermediate_format = args.intermediate_format or ("wav" if args.format == "mp3" else args.format)

    LOG.info("resolved TRM chunk order:")
    for index, path in enumerate(inputs, 1):
        LOG.info("  %03d %s", index, path)

    probes: list[ProbeResult] = []
    for source in inputs:
        probe = probe_audio(
            source,
            ffmpeg=ffmpeg,
            ffprobe=ffprobe,
            decoder=args.decoder,
            probe_seconds=args.probe_seconds,
            temp_dir=temp_dir,
            log_output=args.verbose,
        )
        log_probe_result(probe)
        if probe.status in {"decode_failed", "fallback_probe_failed"}:
            raise ConverterError(f"cannot probe/decode {source.name}: {probe.message}")
        probes.append(probe)

    if args.mode == "split":
        missing_channels = [probe.path.name for probe in probes if probe.channels is None]
        if missing_channels:
            raise ConverterError(
                "cannot split channels because channel count is unknown for: "
                + ", ".join(missing_channels)
            )
        channel_counts = {probe.channels for probe in probes}
        if len(channel_counts) != 1:
            counts = ", ".join(f"{probe.path.name}={probe.channels}" for probe in probes)
            raise ConverterError(f"cannot join/split chunks with different channel counts: {counts}")

    intermediate_outputs: list[Path] = []
    split_outputs_by_channel: dict[int, list[Path]] = {}

    for index, source in enumerate(inputs, 1):
        if args.mode == "split":
            channels = probes[index - 1].channels
            assert channels is not None
            chunk_outputs = [
                intermediate_dir / f"{safe_chunk_stem(index, source)}_ch{channel + 1:02d}.{intermediate_format}"
                for channel in range(channels)
            ]
            convert_split(
                source,
                chunk_outputs,
                channels=channels,
                fmt=intermediate_format,
                decoder_choices=conversion_decoder_choices(probes[index - 1], args.decoder),
                ffmpeg=ffmpeg,
                overwrite=args.overwrite,
                mp3_bitrate=args.mp3_bitrate,
            )
            intermediate_outputs.extend(chunk_outputs)
            for channel, output in enumerate(chunk_outputs, 1):
                split_outputs_by_channel.setdefault(channel, []).append(output)
        else:
            suffix = "_stereo" if args.mode == "stereo" else ""
            output = intermediate_dir / f"{safe_chunk_stem(index, source, suffix)}.{intermediate_format}"
            convert_preserve_or_stereo(
                source,
                output,
                mode=args.mode,
                fmt=intermediate_format,
                decoder_choices=conversion_decoder_choices(probes[index - 1], args.decoder),
                ffmpeg=ffmpeg,
                overwrite=args.overwrite,
                mp3_bitrate=args.mp3_bitrate,
            )
            intermediate_outputs.append(output)

    final_outputs: list[Path] = []
    session_name = session_name_for(input_path, args)

    if args.join:
        if args.mode == "split":
            for channel, channel_inputs in sorted(split_outputs_by_channel.items()):
                output = joined_dir / f"{session_name}_ch{channel:02d}.{args.format}"
                concat_files(
                    channel_inputs,
                    output,
                    fmt=args.format,
                    ffmpeg=ffmpeg,
                    overwrite=args.overwrite,
                    mp3_bitrate=args.mp3_bitrate,
                    temp_dir=temp_dir,
                )
                final_outputs.append(output)
        else:
            suffix = "_stereo" if args.mode == "stereo" else ""
            output = joined_dir / f"{session_name}{suffix}.{args.format}"
            concat_files(
                intermediate_outputs,
                output,
                fmt=args.format,
                ffmpeg=ffmpeg,
                overwrite=args.overwrite,
                mp3_bitrate=args.mp3_bitrate,
                temp_dir=temp_dir,
            )
            final_outputs.append(output)
    elif args.format == "mp3":
        for source in intermediate_outputs:
            output = final_dir / f"{source.stem}.mp3"
            transcode_file(
                source,
                output,
                fmt="mp3",
                ffmpeg=ffmpeg,
                overwrite=args.overwrite,
                mp3_bitrate=args.mp3_bitrate,
            )
            final_outputs.append(output)
    else:
        final_outputs.extend(intermediate_outputs)

    if args.cleanup:
        cleanup_intermediates(intermediate_outputs, final_outputs)

    verify_outputs(final_outputs, "final output check")
    LOG.info("conversion complete")
    for output in final_outputs:
        LOG.info("  output: %s (%d bytes)", output, output.stat().st_size)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert or inspect For The Record / FTR .TRM recordings locally with FFmpeg."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    inspect_parser = subparsers.add_parser(
        "inspect",
        help="inspect RIFF/AVI chunks and WAVEFORMATEX codec tags",
    )
    inspect_parser.add_argument("input", help="TRM/FTR file to inspect")
    inspect_parser.add_argument(
        "--max-chunks",
        type=int,
        default=200,
        help="maximum RIFF chunks to print (default: 200)",
    )
    inspect_parser.set_defaults(func=inspect_command)

    convert_parser = subparsers.add_parser(
        "convert",
        help="convert one TRM/FTR file or a directory of chunks",
    )
    convert_parser.add_argument("input", help="TRM/FTR file or directory")
    convert_parser.add_argument("-o", "--output-dir", help="output directory")
    convert_parser.add_argument(
        "--format",
        choices=["wav", "flac", "mp3"],
        default="wav",
        help="final output format (default: wav)",
    )
    convert_parser.add_argument(
        "--intermediate-format",
        choices=["wav", "flac"],
        help="intermediate decode format; defaults to --format, or wav for MP3 output",
    )
    convert_parser.add_argument(
        "--mode",
        choices=["preserve", "stereo", "split"],
        default="preserve",
        help="channel handling mode (default: preserve)",
    )
    convert_parser.add_argument(
        "--join",
        action="store_true",
        help="concatenate converted chunks into session output(s)",
    )
    convert_parser.add_argument(
        "--session-name",
        help="base name for joined session output; defaults to input directory/file name",
    )
    convert_parser.add_argument(
        "--cleanup",
        action="store_true",
        help="remove intermediate audio files after final outputs are written",
    )
    convert_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="allow replacing existing outputs",
    )
    convert_parser.add_argument(
        "--probe-seconds",
        type=int,
        default=10,
        help="seconds to decode for fallback probing when ffprobe cannot read the source (default: 10)",
    )
    convert_parser.add_argument(
        "--mp3-bitrate",
        default="192k",
        help="bitrate for MP3 listening copies (default: 192k)",
    )
    convert_parser.add_argument(
        "--decoder",
        choices=["auto", "native", "aac", "ftr"],
        default="auto",
        help=(
            "input decoder strategy: auto prefers native FTR when ffprobe reports it, "
            "then falls back to forced AAC/FTR (default: auto)"
        ),
    )
    convert_parser.add_argument(
        "--ffmpeg",
        default="ffmpeg",
        help="ffmpeg executable or path (default: ffmpeg)",
    )
    convert_parser.add_argument(
        "--ffprobe",
        default="ffprobe",
        help="ffprobe executable or path (default: ffprobe)",
    )
    convert_parser.add_argument(
        "--verbose",
        action="store_true",
        help="log ffprobe JSON output as well as FFmpeg stderr",
    )
    convert_parser.set_defaults(func=convert_command)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ConverterError as exc:
        LOG.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        LOG.error("interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
