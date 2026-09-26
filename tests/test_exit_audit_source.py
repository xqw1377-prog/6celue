"""Live vs replay exit-audit isolation."""

from __future__ import annotations

from pathlib import Path

from engine.exit_audit import ExitAuditor
from engine.learning_loop import LearningLoop


def test_record_exit_splits_live_and_replay(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        "engine.v5_state_dir.resolve_v5_state_dir",
        lambda: tmp_path,
        raising=False,
    )
    auditor = ExitAuditor()
    auditor._log_path_live = tmp_path / "exit_audit_live.jsonl"
    auditor._log_path_replay = tmp_path / "exit_audit_replay.jsonl"
    auditor._log_path = auditor._log_path_live

    auditor.record_exit("ETH", "LONG", 0.2, "CLOSE_TRAIL", source="live")
    auditor.record_exit("ETH", "LONG", 0.8, "CLOSE_TRAIL", source="replay")

    live_txt = auditor._log_path_live.read_text(encoding="utf-8")
    replay_txt = auditor._log_path_replay.read_text(encoding="utf-8")
    assert '"source": "live"' in live_txt
    assert '"source": "replay"' not in live_txt
    assert '"source": "replay"' in replay_txt
    assert '"source": "live"' not in replay_txt


def test_learning_loop_ignores_replay(tmp_path: Path):
    loop = LearningLoop(state_dir=str(tmp_path))
    loop.on_trade_result("ETH", 1.0, "CLOSE_TRAIL", source="replay")
    loop.on_trade_result("ETH", -0.2, "CLOSE_STOP", source="live")
    assert loop.global_stats.count == 1
    assert loop.coins["ETH"].trades == 1
    assert loop.state_path.name == "learning_loop_state_live.json"
