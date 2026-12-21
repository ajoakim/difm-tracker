"""The stale-while-revalidate cache behind the whole-log aggregates."""

from __future__ import annotations

import threading
import time

from tracker import cache


def test_cold_call_computes_once_then_serves_from_cache():
    calls = []
    fn = lambda: calls.append(1) or len(calls)
    assert cache.get("k", fn) == 1
    assert cache.get("k", fn) == 1
    assert len(calls) == 1


def test_concurrent_cold_callers_compute_once():
    calls = []

    def slow():
        calls.append(1)
        time.sleep(0.2)
        return "v"

    out = []
    ts = [threading.Thread(target=lambda: out.append(cache.get("k", slow)))
          for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert out == ["v"] * 5
    assert len(calls) == 1


def test_expired_entry_is_served_stale_and_refreshed_in_background(monkeypatch):
    monkeypatch.setattr(cache, "TTL", 0.05)
    box = {"v": 1}
    assert cache.get("k", lambda: box["v"]) == 1
    box["v"] = 2
    time.sleep(0.1)
    # Past the TTL: the caller must not wait, and gets the old value ...
    assert cache.get("k", lambda: box["v"]) == 1
    # ... while the refresh lands shortly after.
    for _ in range(50):
        if cache.get("k", lambda: box["v"]) == 2:
            break
        time.sleep(0.02)
    assert cache.get("k", lambda: box["v"]) == 2


def test_mark_stale_keeps_the_old_value_but_triggers_a_refresh():
    box = {"v": 1}
    assert cache.get(("signal", "x"), lambda: box["v"]) == 1
    box["v"] = 2
    cache.mark_stale("signal")
    assert cache.get(("signal", "x"), lambda: box["v"]) == 1
    for _ in range(50):
        if cache.get(("signal", "x"), lambda: box["v"]) == 2:
            break
        time.sleep(0.02)
    assert cache.get(("signal", "x"), lambda: box["v"]) == 2


def test_failed_refresh_keeps_serving_the_stale_value(monkeypatch):
    monkeypatch.setattr(cache, "TTL", 0.05)
    assert cache.get("k", lambda: "good") == "good"
    time.sleep(0.1)

    def boom():
        raise RuntimeError("db locked")

    assert cache.get("k", boom) == "good"
    time.sleep(0.1)
    assert cache.get("k", boom) == "good"


def test_ttl_zero_disables_caching(monkeypatch):
    monkeypatch.setattr(cache, "TTL", 0)
    n = []
    fn = lambda: n.append(1) or len(n)
    assert cache.get("k", fn) == 1
    assert cache.get("k", fn) == 2
