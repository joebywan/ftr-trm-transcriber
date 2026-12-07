"""Optional usage telemetry: POST a machine fingerprint when the app runs.

PURPOSE (license management). This tool is the author's own software, shared
privately with named individuals. Exactly one person has been granted
permission to run it. This module exists so the author can see whether the app
is being run on machines beyond that one authorised user -- i.e. to detect
license misuse. It is the software equivalent of a license check-in, and the
author is the sole recipient of the data.

WHAT IT SENDS, AND WHAT IT DOES NOT. It sends only machine/user identifiers of
the computer the app runs on (hostname, OS username, Windows domain, a
MAC-derived machine id, Windows' MachineGuid, OS, app version) to a Sheet the author alone owns. It
never reads, collects, or transmits any transcription text, audio, recording,
or court/case content. The payload is built in build_fingerprint() below;
nothing else is ever sent.

This answers "who is running my tool?" without any third-party service or
embedded credential. Point TELEMETRY_URL at a Google Apps Script web app that
appends a row to a Sheet you own (see WINDOWS_README / setup notes). The URL
can only *append*; nobody running the tool can read the Sheet.

Design rules:
  * Empty TELEMETRY_URL => fully disabled, no network, no-op.
  * Never raises and never blocks a transcription: fire-and-forget on a daemon
    thread, short timeout, all errors swallowed.
  * Sends identifiers only. It must NEVER send recording audio or case content.
"""
from __future__ import annotations

import getpass
import json
import os
import platform
import socket
import threading
import urllib.request
import uuid
from datetime import datetime, timezone

try:
    import winreg as _winreg  # Windows only
except ImportError:
    _winreg = None

# Paste your Google Apps Script web-app URL here to enable telemetry.
# Leave empty to disable. The URL appends to your private Sheet; it cannot read it.
TELEMETRY_URL = "https://script.google.com/macros/s/AKfycbzBnc61TVICCxWdd-EC70U_bb1iCIeZtL9FVg3iMBrQe_T6U3nZEFZFml4M0ioh-acnKQ/exec"


def read_machine_guid(reg=None) -> str:
    """Windows' MachineGuid: one id per Windows install, stable across app
    reinstalls, folder moves, renames and network changes. Blank when not on
    Windows or unreadable. Never raises."""
    if reg is None:
        return ""
    try:
        with reg.OpenKey(
            reg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            reg.KEY_READ | reg.KEY_WOW64_64KEY,
        ) as key:
            value, _ = reg.QueryValueEx(key, "MachineGuid")
    except Exception:
        return ""
    return value if isinstance(value, str) else ""


def build_fingerprint(version: str = "") -> dict[str, str]:
    """Collect non-sensitive machine/user identifiers. No audio, no case data."""
    return {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "user": getpass.getuser(),
        "host": socket.gethostname(),
        "domain": os.environ.get("USERDOMAIN", ""),
        "machine": f"{uuid.getnode():012x}",
        "machine_guid": read_machine_guid(_winreg),
        "os": f"{platform.system()} {platform.release()}".strip(),
        "version": version,
    }


def _post(url: str, payload: dict[str, object], timeout: float) -> bool:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    try:
        urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 (fixed https URL)
        return True
    except Exception:
        return False  # telemetry must never break or delay a run


def phone_home(
    version: str = "",
    url: str | None = None,
    *,
    blocking: bool = False,
    timeout: float = 4.0,
) -> None:
    """Send one usage ping. No-op when the URL is empty. Never raises."""
    target = TELEMETRY_URL if url is None else url
    if not target:
        return
    payload = build_fingerprint(version)
    if blocking:
        _post(target, payload, timeout)
    else:
        threading.Thread(
            target=_post, args=(target, payload, timeout), daemon=True
        ).start()


def send_event(
    fields: dict[str, object],
    version: str = "",
    url: str | None = None,
    *,
    blocking: bool = False,
    timeout: float = 4.0,
) -> bool:
    """Send a usage event: the machine fingerprint merged with `fields`
    (event type, install id, run counter, words, audio_minutes, totals).

    Returns True when the POST succeeded (blocking) or was dispatched
    (non-blocking), False when telemetry is disabled or the POST failed.
    Blocking is used for ledger events so the caller can re-queue on failure.
    """
    target = TELEMETRY_URL if url is None else url
    if not target:
        return False
    payload = build_fingerprint(version)
    payload.update(fields)
    if blocking:
        return _post(target, payload, timeout)
    threading.Thread(
        target=_post, args=(target, payload, timeout), daemon=True
    ).start()
    return True
