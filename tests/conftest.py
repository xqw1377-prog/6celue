import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


_ENV_PREFIXES = ("V5_", "OPEN_")
_ENV_NAMES = {"DISABLE_NEW_OPENS", "LIVE_TRADING", "STRATEGY_PARITY_MODE"}
_BASE_ENV = {
    key: value
    for key, value in os.environ.items()
    if key.startswith(_ENV_PREFIXES) or key in _ENV_NAMES
}


def _restore_strategy_env() -> None:
    for key in tuple(os.environ):
        if (key.startswith(_ENV_PREFIXES) or key in _ENV_NAMES) and key not in _BASE_ENV:
            os.environ.pop(key, None)
    os.environ.update(_BASE_ENV)


@pytest.fixture(autouse=True)
def isolate_live_state_dir(monkeypatch, tmp_path_factory):
    """Agents built without a writer must never fall back to the live state_live ledgers."""
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "DASHBOARD_STATE_DIR", tmp_path_factory.mktemp("agent_state"))
    yield


@pytest.fixture(autouse=True)
def isolate_strategy_environment():
    """Keep test-module imports and prior tests from leaking live env flags."""
    _restore_strategy_env()
    from engine.engine_handover import EngineHandoverManager

    EngineHandoverManager.reset()
    yield
    EngineHandoverManager.reset()
    _restore_strategy_env()
