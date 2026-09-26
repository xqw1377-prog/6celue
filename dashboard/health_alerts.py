"""Dashboard top-bar health helpers (no Streamlit import)."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def hermes_parity_warnings(latest_hermes_review: Any) -> list[tuple[str, str]]:
    """Only warn when a real same-day parity report exists and fails.

    Midnight review's ``review_count`` is coins-with-drift-flags, not the
    parity sample size. An empty/missing replay file must not become
    ``覆盖不足 0/22``.
    """
    if not isinstance(latest_hermes_review, dict) or not latest_hermes_review:
        return []
    inputs = latest_hermes_review.get("inputs") if isinstance(latest_hermes_review.get("inputs"), dict) else {}
    sel = inputs.get("parity_report_selection") if isinstance(inputs.get("parity_report_selection"), dict) else {}
    parity_report = str(inputs.get("parity_report") or "").strip()
    if "available" in sel:
        available = bool(sel.get("available"))
    else:
        available = bool(parity_report)
    if not available:
        return []

    try:
        coverage = int(sel.get("coverage") or 0)
    except (TypeError, ValueError):
        coverage = 0
    try:
        expected = int(sel.get("expected") or 0)
    except (TypeError, ValueError):
        expected = 0
    try:
        strict_linked = int(sel.get("strict_linked_matched") or 0)
    except (TypeError, ValueError):
        strict_linked = 0
    try:
        live_closes = int(sel.get("live_closes") or 0)
    except (TypeError, ValueError):
        live_closes = 0

    if expected <= 0:
        return []

    parity_name = Path(parity_report).name if parity_report else "—"
    out: list[tuple[str, str]] = []
    if coverage < expected:
        out.append(("warning", f"Hermes parity 覆盖不足：{coverage}/{expected}，当前报告 `{parity_name}`。"))
    if live_closes > 0 and strict_linked <= 0:
        out.append(("warning", f"Hermes strict linked 样本为 0：当前报告 `{parity_name}`。"))
    return out
