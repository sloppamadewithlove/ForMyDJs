"""GitHub release checks and their short-lived on-disk cache."""

import json
import re
import time
import urllib.error
import urllib.request

from app.config import (
    GITHUB_REPO,
    UPDATE_CACHE,
    UPDATE_CHECK_MAX_AGE_SECONDS,
    UPDATE_CHECK_TIMEOUT_SECONDS,
    VERSION,
)


def _parse_version(value):
    """Parse a semver-ish string while ignoring prefixes and prereleases."""
    if not value:
        return (0, 0, 0)
    cleaned = value.strip().lstrip("vV")
    base = re.split(r"[-+]", cleaned, maxsplit=1)[0]
    parts = []
    for chunk in base.split("."):
        match = re.match(r"^(\d+)", chunk)
        parts.append(int(match.group(1)) if match else 0)
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:3])


def version_is_newer(candidate, current):
    """Return whether candidate represents a strictly newer version."""
    return _parse_version(candidate) > _parse_version(current)


def _read_update_cache():
    try:
        if not UPDATE_CACHE.exists():
            return None
        age = time.time() - UPDATE_CACHE.stat().st_mtime
        if age > UPDATE_CHECK_MAX_AGE_SECONDS:
            return None
        return json.loads(UPDATE_CACHE.read_text())
    except (OSError, ValueError):
        return None


def _write_update_cache(payload):
    try:
        UPDATE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        UPDATE_CACHE.write_text(json.dumps(payload))
    except OSError:
        pass


def check_for_update(force=False, timeout=UPDATE_CHECK_TIMEOUT_SECONDS):
    """Return the latest GitHub release status, using a six-hour cache."""
    if not force:
        cached = _read_update_cache()
        if cached:
            cached["current"] = VERSION
            latest_cached = cached.get("latest") or ""
            cached["update_available"] = bool(latest_cached) and version_is_newer(latest_cached, VERSION)
            cached["source"] = "cache"
            return cached

    payload = {
        "current": VERSION,
        "latest": None,
        "update_available": False,
        "html_url": None,
        "checked_at": int(time.time()),
        "source": "network",
    }
    url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"ForMyDJ/{VERSION}",
    })
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
        latest = data.get("tag_name") or data.get("name") or ""
        payload["latest"] = latest
        payload["html_url"] = data.get("html_url")
        payload["update_available"] = bool(latest) and version_is_newer(latest, VERSION)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, OSError) as exc:
        payload["error"] = str(exc)

    _write_update_cache(payload)
    return payload
