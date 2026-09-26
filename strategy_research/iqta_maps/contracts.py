"""Shared contracts: research envelope, PnL kinds, curve lineage."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class PnlMetricKind(str, Enum):
    """Three PnL concepts — do not conflate in UI or aggregation."""

    PERIOD_REALIZED_NET = "period_realized_net"
    PERIOD_TOTAL = "period_total"
    CUMULATIVE = "cumulative"


class IncomeSourceKind(str, Enum):
    EXCHANGE_TRADE_BOOK = "EXCHANGE_TRADE_BOOK"
    WALLET_DAY_LEDGER = "WALLET_DAY_LEDGER"
    LOCAL_TRADES_JSONL = "LOCAL_TRADES_JSONL"
    OFFLINE_REPLAY = "OFFLINE_REPLAY"
    RESEARCH_COUNTERFACTUAL = "RESEARCH_COUNTERFACTUAL"


class SymbolRole(str, Enum):
    TRADE = "TRADE"
    OBSERVER = "OBSERVER"


class ReconcileStatus(str, Enum):
    MATCHED = "MATCHED"
    MISMATCH = "MISMATCH"
    LOCAL_ONLY = "LOCAL_ONLY"
    EXCHANGE_ONLY = "EXCHANGE_ONLY"
    UNKNOWN = "UNKNOWN"
    HOLD = "HOLD"


def research_output_envelope(**extra: Any) -> dict[str, Any]:
    base = {
        "research_only": True,
        "generation_mode": "OFFLINE_RESEARCH",
        "grants_entry_permission": False,
        "execution_order_id": None,
    }
    base.update(extra)
    return base


@dataclass(frozen=True)
class CurveLineage:
    """Every displayed PnL series must carry full lineage."""

    source: IncomeSourceKind
    run_id: str
    account_scope: str
    execution_model_version: str
    metric: PnlMetricKind

    def as_dict(self) -> dict[str, Any]:
        return {
            "source": self.source.value,
            "run_id": self.run_id,
            "account_scope": self.account_scope,
            "execution_model_version": self.execution_model_version,
            "metric": self.metric.value,
        }
