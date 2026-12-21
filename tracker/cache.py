"""A small stale-while-revalidate cache for the whole-log aggregates.

`/api/channels`, `/api/channels/signal` and `/api/timeline` each aggregate
every play in the log (through the `play_totals` view). On a multi-million
row log that is 2-20 s per call, and the first page load makes all three.

The numbers they report only move when the poller records a play, which is
once a minute, so recomputing them per request buys nothing. This serves the
last computed value instantly and refreshes it in one background thread once
it is older than the TTL — nobody waits on the refresh except the very first
caller (which `warm()` at startup is there to pre-empt).
"""

from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any, Callable, Hashable

log = logging.getLogger("tracker.cache")

# 0 disables caching (every call computes synchronously).
TTL = float(os.environ.get("DIFM_CACHE_TTL", "60"))

_lock = threading.Lock()
# key -> (value, computed_at_monotonic, stale_flag)
_entries: dict[Hashable, tuple[Any, float, bool]] = {}
_refreshing: set[Hashable] = set()
# Per-key lock so concurrent first callers compute once, not N times.
_compute_locks: dict[Hashable, threading.Lock] = {}


def _compute(key: Hashable, fn: Callable[[], Any]) -> Any:
    value = fn()
    with _lock:
        _entries[key] = (value, time.monotonic(), False)
    return value


def _refresh(key: Hashable, fn: Callable[[], Any]) -> None:
    try:
        _compute(key, fn)
    except Exception:  # keep serving the stale value; try again next request
        log.exception("cache refresh failed", extra={"key": str(key)})
    finally:
        with _lock:
            _refreshing.discard(key)


def get(key: Hashable, fn: Callable[[], Any]) -> Any:
    """Return the cached value for `key`, computing it with `fn` if needed."""
    if TTL <= 0:
        return fn()

    with _lock:
        entry = _entries.get(key)
        if entry is not None:
            value, at, stale = entry
            if not stale and time.monotonic() - at < TTL:
                return value
            # Stale: hand back the old value now, refresh once in background.
            if key not in _refreshing:
                _refreshing.add(key)
                threading.Thread(
                    target=_refresh, args=(key, fn), daemon=True,
                    name="cache-refresh",
                ).start()
            return value
        lock = _compute_locks.setdefault(key, threading.Lock())

    # Cold: nothing to serve. One caller computes; the rest wait for it.
    with lock:
        with _lock:
            entry = _entries.get(key)
        if entry is not None:
            return entry[0]
        return _compute(key, fn)


def mark_stale(prefix: str | None = None) -> None:
    """Keep serving the old values, but refresh on the next request.

    Used when a user flag changes (star/own/hide): the aggregates should catch
    up soon, without making that request or the next one wait for a recompute.
    """
    with _lock:
        for key, (value, at, _) in list(_entries.items()):
            if prefix is None or (isinstance(key, tuple) and key[0] == prefix):
                _entries[key] = (value, at, True)


def warm(jobs: list[tuple[Hashable, Callable[[], Any]]]) -> None:
    """Fill the cache in the background so the first visitor finds it hot.

    One thread per job: each is a single-threaded SQLite scan, so running them
    side by side shortens the cold window after a restart to the slowest job
    instead of the sum of all of them.
    """
    def run(key: Hashable, fn: Callable[[], Any]) -> None:
        try:
            get(key, fn)
        except Exception:
            log.exception("cache warm failed", extra={"key": str(key)})

    for key, fn in jobs:
        threading.Thread(target=run, args=(key, fn), daemon=True,
                         name="cache-warm").start()


def clear() -> None:
    with _lock:
        _entries.clear()
        _refreshing.clear()
        _compute_locks.clear()
