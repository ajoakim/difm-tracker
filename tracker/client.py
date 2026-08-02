"""Thin client for AudioAddict's undocumented metadata endpoints.

Everything here is reverse-engineered from open-source clients, so parsing is
deliberately defensive: response shapes have changed before and will again.
No audio is fetched — only the now-playing metadata DI already shows publicly.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

log = logging.getLogger(__name__)

API = "https://api.audioaddict.com/v1"

# The batch endpoint expects a Basic header. It is a fixed dummy credential
# baked identically into every public client — not account-specific. If this
# stops working, lift the current value from any maintained AudioAddict client.
DUMMY_AUTH = "Basic <redacted — see .env.example>"

HEADERS = {
    "Authorization": DUMMY_AUTH,
    "User-Agent": "difm-tracker/0.1 (personal listening log)",
    "Accept": "application/json",
}


class AudioAddict:
    def __init__(self, network: str = "di", timeout: float = 20.0):
        self.network = network
        self._client = httpx.Client(headers=HEADERS, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _get(self, path: str) -> Any:
        url = f"{API}/{self.network}/{path}"
        resp = self._client.get(url)
        resp.raise_for_status()
        return resp.json()

    def channels(self) -> dict[str, dict]:
        """Map channel id (as str) -> {key, name}."""
        out: dict[str, dict] = {}
        for ch in self._get("channels") or []:
            cid = str(ch.get("id", "")).strip()
            if not cid:
                continue
            out[cid] = {
                "key": ch.get("key") or ch.get("director") or cid,
                "name": ch.get("name") or ch.get("key") or cid,
            }
        return out

    def track_history(self) -> dict[str, dict]:
        """Latest track per channel. Returns channel id (str) -> track dict.

        Seen in the wild as either a dict keyed by channel id, or a list of
        objects carrying a channel_id. Handle both.
        """
        raw = self._get("track_history")
        out: dict[str, dict] = {}

        if isinstance(raw, dict):
            for cid, entry in raw.items():
                item = entry[0] if isinstance(entry, list) and entry else entry
                if isinstance(item, dict):
                    out[str(cid)] = item
        elif isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                cid = item.get("channel_id") or item.get("channel", {}).get("id")
                if cid is not None:
                    out[str(cid)] = item
        else:
            log.warning("Unexpected track_history payload: %s", type(raw))

        return out


def extract_strings(item: dict) -> tuple[str, str, str]:
    """Pull (raw, artist, title) out of a track object, whatever shape it is."""
    artist = (item.get("artist") or "").strip()
    title = (item.get("title") or "").strip()

    if isinstance(item.get("track"), dict):
        inner = item["track"]
        artist = artist or (inner.get("artist") or "").strip()
        title = title or (inner.get("title") or "").strip()

    raw = (
        item.get("track")
        if isinstance(item.get("track"), str)
        else item.get("display_title") or item.get("name") or ""
    )
    return str(raw).strip(), artist, title
