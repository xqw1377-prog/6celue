import json
from types import SimpleNamespace

from engine.kill_switch import KillSwitch
from engine.live.risk_guards import _equity_drawdown_pct


def _writer(total, upnl=0.0):
    balance = SimpleNamespace(total_balance=total, unrealized_pnl=upnl)
    return SimpleNamespace(_state=SimpleNamespace(balance=balance))


def _ledger(path, wallet0=298.0, wallet1=315.0, aligned=True):
    (path / "wallet_day_ledger.json").write_text(
        json.dumps(
            {
                "wallet": {"wallet0": wallet0, "wallet1": wallet1},
                "exchange_income": {"transfer": 0.0},
                "recon": {"aligned": aligned},
            }
        ),
        encoding="utf-8",
    )


def test_foreign_paper_hwm_resets_only_with_reconciled_live_ledger(tmp_path):
    _ledger(tmp_path)
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": 10000.0, "transfer_adj": 0.0}),
        encoding="utf-8",
    )

    assert _equity_drawdown_pct(_writer(315.0), tmp_path) == 0.0
    doc = json.loads((tmp_path / "equity_hwm.json").read_text(encoding="utf-8"))
    assert doc["peak_equity"] == 315.0


def test_plausible_live_hwm_is_not_reset(tmp_path):
    _ledger(tmp_path)
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": 400.0, "transfer_adj": 0.0}),
        encoding="utf-8",
    )

    assert _equity_drawdown_pct(_writer(315.0), tmp_path) == -0.2125


def test_untrusted_paper_equity_does_not_raise_or_wipe_hwm(tmp_path):
    _ledger(tmp_path, wallet0=319.21554, wallet1=269.64125819)
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps(
            {
                "peak_equity": 373.971,
                "last_equity": 280.43,
                "transfer_adj": 0.0,
                "init_boundary": False,
            }
        ),
        encoding="utf-8",
    )

    dd = _equity_drawdown_pct(_writer(10000.0), tmp_path)
    doc = json.loads((tmp_path / "equity_hwm.json").read_text(encoding="utf-8"))
    assert abs(float(doc["peak_equity"]) - 373.971) < 1e-9
    assert abs(float(doc["last_equity"]) - 280.43) < 1e-9
    assert abs(dd - (280.43 - 373.971) / 373.971) < 1e-9


def test_open_upnl_uses_live_equity_and_trips_at_25pct(tmp_path):
    peak = 332.05572981
    _ledger(tmp_path, wallet0=315.0, wallet1=310.31)
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": peak, "last_equity": 304.83164425, "transfer_adj": 0.0}),
        encoding="utf-8",
    )
    dd = _equity_drawdown_pct(_writer(310.31, upnl=227.0 - 310.31), tmp_path)
    assert dd < -0.25
    ks = KillSwitch(max_drawdown_pct=0.25, stop_flag_path=str(tmp_path / "nostop.flag"))
    stop, reason = ks.check(current_drawdown=dd, parity_gap=0.0)
    assert stop is True
    assert "DRAWDOWN" in reason
    doc = json.loads((tmp_path / "equity_hwm.json").read_text(encoding="utf-8"))
    assert abs(float(doc["peak_equity"]) - peak) < 1e-6
    assert abs(float(doc["last_equity"]) - 227.0) < 1e-6


def test_matching_wallet_records_a_higher_equity_peak(tmp_path):
    _ledger(tmp_path, wallet0=350.0, wallet1=364.64)
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": 332.06, "last_equity": 332.06, "transfer_adj": 0.0}),
        encoding="utf-8",
    )
    dd = _equity_drawdown_pct(_writer(364.64, upnl=10.69), tmp_path)
    assert abs(dd) < 1e-9
    doc = json.loads((tmp_path / "equity_hwm.json").read_text(encoding="utf-8"))
    assert abs(float(doc["peak_equity"]) - 375.33) < 1e-6


def test_suspicious_wallet_reports_the_worse_drawdown_and_does_not_write(tmp_path):
    peak = 332.05572981
    last = 304.83164425
    _ledger(tmp_path, wallet0=315.0, wallet1=310.31)
    (tmp_path / "equity_hwm.json").write_text(
        json.dumps({"peak_equity": peak, "last_equity": last, "transfer_adj": 0.0}),
        encoding="utf-8",
    )
    dd = _equity_drawdown_pct(_writer(100.0, upnl=-10.0), tmp_path)
    frozen = (last - peak) / peak
    live = (90.0 - peak) / peak
    assert abs(dd - min(frozen, live)) < 1e-9
    assert dd < -0.25
    doc = json.loads((tmp_path / "equity_hwm.json").read_text(encoding="utf-8"))
    assert abs(float(doc["peak_equity"]) - peak) < 1e-9
    assert abs(float(doc["last_equity"]) - last) < 1e-9
