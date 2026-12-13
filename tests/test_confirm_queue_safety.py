from engine.live import confirm_queue as cq


def _item(now: float, *, expires_at: float) -> dict:
    return {
        "signal_id": "FETUSDT|MR|1|SHORT|test",
        "symbol": "FETUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": now - 60.0,
        "created_bar_ts": 1,
        "required_confirm_bars": 1,
        "confirmed_bars": 1,
        "expires_at": expires_at,
        "portfolio_snapshot_version": "test",
        "status": "CONFIRMED",
    }


def test_atomic_claim_expires_confirmed_signal_past_ttl(tmp_path, monkeypatch):
    now = 10_000.0
    monkeypatch.setattr(cq.time, "time", lambda: now)
    cq.upsert_item(_item(now, expires_at=now - 1.0), tmp_path)

    claimed = cq.claim_confirmed(
        "FETUSDT|MR|1|SHORT|test",
        worker="test-worker",
        state_dir=tmp_path,
    )

    assert claimed is None
    saved = cq.load_items(tmp_path)[0]
    assert saved["status"] == "EXPIRED"
    assert saved["consume_reason"] == "STALE_CONFIRMED:SIGNAL_TTL_EXPIRED"


def test_atomic_claim_expires_signal_past_max_age(tmp_path, monkeypatch):
    now = 20_000.0
    monkeypatch.setenv("V5_CONFIRM_SIGNAL_MAX_AGE_S", "300")
    monkeypatch.setattr(cq.time, "time", lambda: now)
    item = _item(now, expires_at=now + 60.0)
    item["created_at"] = now - 301.0
    cq.upsert_item(item, tmp_path)

    assert cq.claim_confirmed(
        item["signal_id"], worker="test-worker", state_dir=tmp_path,
    ) is None
    assert cq.load_items(tmp_path)[0]["consume_reason"].endswith("SIGNAL_MAX_AGE")


def test_atomic_claim_accepts_fresh_confirmed_signal(tmp_path, monkeypatch):
    now = 30_000.0
    monkeypatch.setattr(cq.time, "time", lambda: now)
    item = _item(now, expires_at=now + 60.0)
    cq.upsert_item(item, tmp_path)

    claimed = cq.claim_confirmed(
        item["signal_id"], worker="test-worker", state_dir=tmp_path,
    )

    assert claimed is not None
    assert claimed["status"] == "CLAIMED"
    assert claimed["claimed_at"] == now


def test_claim_ages_from_confirm_time_not_four_hour_arm(tmp_path, monkeypatch):
    """A 4h signal id keeps created_at at arm time. Confirm can take >300s."""
    now = 50_000.0
    monkeypatch.setenv("V5_CONFIRM_SIGNAL_MAX_AGE_S", "300")
    monkeypatch.setattr(cq.time, "time", lambda: now)
    waiting = _item(now, expires_at=now + 600.0)
    waiting["status"] = "WAITING"
    waiting["confirmed_bars"] = 3
    waiting["required_confirm_bars"] = 4
    waiting["created_at"] = now - 900.0
    cq.upsert_item(waiting, tmp_path)

    confirmed = dict(waiting)
    confirmed["status"] = "CONFIRMED"
    confirmed["confirmed_bars"] = 4
    cq.upsert_item(confirmed, tmp_path)
    saved = cq.load_items(tmp_path)[0]
    assert float(saved["confirmed_ready_at"]) == now
    assert float(saved["created_at"]) == now - 900.0

    claimed = cq.claim_confirmed(
        waiting["signal_id"], worker="test-worker", state_dir=tmp_path,
    )
    assert claimed is not None
    assert claimed["status"] == "CLAIMED"


def test_confirmed_ready_stamp_is_not_refreshed_by_later_upsert(tmp_path, monkeypatch):
    now = 60_000.0
    monkeypatch.setenv("V5_CONFIRM_SIGNAL_MAX_AGE_S", "300")
    monkeypatch.setattr(cq.time, "time", lambda: now)
    item = _item(now, expires_at=now + 600.0)
    item["created_at"] = now - 900.0
    item["confirmed_ready_at"] = now - 301.0
    cq.save_items([item], tmp_path)
    cq.upsert_item(dict(item), tmp_path)

    assert cq.claim_confirmed(
        item["signal_id"], worker="test-worker", state_dir=tmp_path,
    ) is None
    assert cq.load_items(tmp_path)[0]["consume_reason"].endswith("SIGNAL_MAX_AGE")


def test_bulk_expiry_removes_all_stale_confirmed_candidates(tmp_path, monkeypatch):
    now = 40_000.0
    monkeypatch.setenv("V5_CONFIRM_SIGNAL_MAX_AGE_S", "300")
    fresh = _item(now, expires_at=now + 60.0)
    stale_ttl = {**_item(now, expires_at=now - 1.0), "signal_id": "ttl"}
    stale_age = {
        **_item(now, expires_at=now + 60.0),
        "signal_id": "age",
        "created_at": now - 301.0,
    }
    stale_waiting = {
        **_item(now, expires_at=now + 60.0),
        "signal_id": "waiting",
        "status": "WAITING",
        "confirmed_bars": 0,
        "created_at": now - 301.0,
    }
    cq.save_items([fresh, stale_ttl, stale_age, stale_waiting], tmp_path)

    assert cq.expire_stale_confirmed(tmp_path, now=now) == 3
    saved = {item["signal_id"]: item for item in cq.load_items(tmp_path)}
    assert saved[fresh["signal_id"]]["status"] == "CONFIRMED"
    assert saved["ttl"]["status"] == "EXPIRED"
    assert saved["age"]["status"] == "EXPIRED"
    assert saved["waiting"]["status"] == "EXPIRED"
    assert cq.expire_stale_confirmed(tmp_path, now=now) == 0


def test_expiry_never_clears_submitted_candidates_reconcile_duty(tmp_path, monkeypatch):
    """Regression introduced by the lag fix (now repaired): age only expires unsubmitted candidates."""
    now = 1_800_000_000.0
    monkeypatch.setenv("V5_CONFIRM_SIGNAL_MAX_AGE_S", "300")
    monkeypatch.setattr(cq.time, "time", lambda: now)
    old = {"created_at": now - 2 * 86400.0, "expires_at": now - 86400.0, "confirmed_ready_at": now - 2 * 86400.0}
    inflight = [
        {**_item(now, expires_at=0.0), **old, "signal_id": f"inflight-{st}", "status": st}
        for st in sorted(cq.INFLIGHT - {"CLAIMED"})
    ]
    unsubmitted = {**_item(now, expires_at=0.0), **old, "signal_id": "stale-confirmed"}
    cq.save_items(inflight + [unsubmitted], tmp_path)

    assert cq.expire_stale_confirmed(tmp_path) == 1
    saved = {item["signal_id"]: item for item in cq.load_items(tmp_path)}
    assert saved["stale-confirmed"]["status"] == "EXPIRED"
    for item in inflight:
        assert saved[item["signal_id"]]["status"] == item["status"], item["status"]
