"""Live disk GC: stale tmp leftovers, jsonl caps, old live logs. Never touch live state."""
from __future__ import annotations

import time
from pathlib import Path

from engine.live import disk_gc as gc


def test_stale_tmp_deleted_but_fresh_and_state_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_DISK_GC_ENABLE", "1")
    monkeypatch.setenv("V5_DISK_GC_TMP_AGE_S", "60")
    gc.reset_disk_gc_throttle()
    stale = tmp_path / "state.json.tmp.111.1"
    stale.write_text("junk", encoding="utf-8")
    import os

    stale_mtime = time.time() - 600
    os.utime(stale, (stale_mtime, stale_mtime))
    fresh = tmp_path / "state.json.tmp.222.2"
    fresh.write_text("inflight", encoding="utf-8")
    state = tmp_path / "state.json"
    state.write_text('{"ok":1}', encoding="utf-8")
    event = tmp_path / "event_state.json"
    event.write_text('{"mode":"NORMAL"}', encoding="utf-8")
    out = gc.run_disk_gc(tmp_path, now=time.time(), force=True)
    assert out["skipped"] is False
    assert not stale.exists()
    assert fresh.exists()
    assert state.exists()
    assert event.exists()


def test_jsonl_trim_keeps_tail(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_DISK_GC_ENABLE", "1")
    monkeypatch.setenv("V5_DISK_GC_JSONL_MAX_MB", "1")
    gc.reset_disk_gc_throttle()
    p = tmp_path / "execution_events.jsonl"
    lines = [f'{{"i":{i},"pad":"{("x"*200)}"}}' for i in range(80000)]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = p.stat().st_size
    assert before > 8 * 1024 * 1024
    gc.run_disk_gc(tmp_path, force=True)
    after = p.stat().st_size
    assert after < before
    assert after <= 8 * 1024 * 1024 + 4096
    tail = p.read_text(encoding="utf-8").strip().splitlines()[-1]
    assert '"i":79999' in tail
    trades = tmp_path / "trades.jsonl"
    trades.write_text('{"t":1}\n{"t":2}\n', encoding="utf-8")
    gc.reset_disk_gc_throttle()
    gc.run_disk_gc(tmp_path, force=True)
    assert trades.read_text(encoding="utf-8").count("\n") == 2


def test_old_live_logs_removed_current_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_DISK_GC_ENABLE", "1")
    monkeypatch.setenv("V5_DISK_GC_LIVE_LOG_DAYS", "2")
    gc.reset_disk_gc_throttle()
    logs = tmp_path / "logs"
    logs.mkdir()
    now = time.time()
    old = logs / "live_20260901_000000.out.log"
    old.write_text("old", encoding="utf-8")
    import os

    os.utime(old, (now - 10 * 86400, now - 10 * 86400))
    cur = logs / "live_20260917_112702.out.log"
    cur.write_text("current", encoding="utf-8")
    os.utime(cur, (now - 10, now - 10))
    err = logs / "live_20260917_112702.err.log"
    err.write_text("err", encoding="utf-8")
    os.utime(err, (now - 10, now - 10))
    gc.run_disk_gc(tmp_path, now=now, force=True)
    assert not old.exists()
    assert cur.exists()
    assert err.exists()


def test_throttle_skips_second_call(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_DISK_GC_ENABLE", "1")
    monkeypatch.setenv("V5_DISK_GC_INTERVAL_S", "600")
    gc.reset_disk_gc_throttle()
    first = gc.run_disk_gc(tmp_path, force=False)
    assert first["skipped"] is False
    second = gc.run_disk_gc(tmp_path, force=False)
    assert second["skipped"] is True
