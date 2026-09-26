import json
from types import SimpleNamespace

from engine.live.risk_guards import _equity_drawdown_pct


def _writer(total):
    balance = SimpleNamespace(total_balance=total, unrealized_pnl=0.0)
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
