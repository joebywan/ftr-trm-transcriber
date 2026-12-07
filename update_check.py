"""Check GitHub for a newer release so the app can prompt the user to update.

Pure stdlib and no tkinter, so it is unit-testable. The HTTP call is isolated
behind an injectable `fetch` callable, so tests never touch the network. Every
failure -- offline, rate-limited, no releases yet, bad JSON -- is swallowed and
reported as "no update": an update check must never break or block the app.

Only public GitHub release metadata is read (the latest tag and its page URL).
Nothing is sent: this is a plain GET, with a generic User-Agent and no
identifying information about the user or their machine.
"""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Callable, NamedTuple, Optional

REPO = "joebywan/ftr-trm-transcriber"
REPO_URL = f"https://github.com/{REPO}"
_API = "https://api.github.com/repos/{repo}/releases/latest"
_USER_AGENT = "ftr-trm-transcriber-update-check"


class Release(NamedTuple):
    version: str  # tag with any leading "v" stripped, e.g. "1.2.0"
    tag: str      # raw tag as published, e.g. "v1.2.0"
    url: str      # the release's page on GitHub (falls back to the repo URL)


def parse_version(text: str) -> tuple[int, ...]:
    """Lenient numeric version tuple: 'v1.2.3' -> (1, 2, 3).

    Returns an empty tuple for anything with no digits (e.g. 'nightly').
    """
    return tuple(int(n) for n in re.findall(r"\d+", text or ""))


def is_newer(latest: str, current: str) -> bool:
    """True when `latest` is a strictly higher version than `current`.

    Numeric components are compared after zero-padding to equal length, so
    "1.0" and "1.0.0" compare equal. An unparseable `latest` is never newer.
    """
    lv = parse_version(latest)
    if not lv:
        return False
    cv = parse_version(current)
    width = max(len(lv), len(cv))
    lv += (0,) * (width - len(lv))
    cv += (0,) * (width - len(cv))
    return lv > cv


def _http_get(url: str, timeout: float) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/vnd.github+json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (fixed https URL)
        return resp.read().decode("utf-8")


def fetch_latest_release(
    repo: str = REPO,
    fetch: Optional[Callable[[str, float], str]] = None,
    timeout: float = 4.0,
) -> Optional[Release]:
    """The repo's latest published release, or None on any problem (no release
    yet, offline, rate-limited, unexpected payload)."""
    getter = _http_get if fetch is None else fetch
    try:
        data = json.loads(getter(_API.format(repo=repo), timeout))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or "").strip()
    if not tag:
        return None
    url = str(data.get("html_url") or "").strip() or f"https://github.com/{repo}"
    return Release(version=tag.lstrip("vV"), tag=tag, url=url)


def check_for_update(
    current_version: str,
    repo: str = REPO,
    fetch: Optional[Callable[[str, float], str]] = None,
    timeout: float = 4.0,
) -> Optional[Release]:
    """Return the latest Release when it is newer than `current_version`,
    otherwise None. Never raises."""
    try:
        latest = fetch_latest_release(repo, fetch=fetch, timeout=timeout)
    except Exception:
        return None
    if latest is None:
        return None
    return latest if is_newer(latest.version, current_version) else None
