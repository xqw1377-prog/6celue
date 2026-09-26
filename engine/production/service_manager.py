"""Production Trading OS - Unified service manager.

This is the main entry point for the production system.
It manages all services and ensures proper startup/shutdown.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("V5_DIAGNOSTICS_LOG_DISABLE", "1")


class ServiceManager:
    """Manages all production services."""

    def __init__(self):
        self.services = {}
        self.running = False
        self.start_time = None

    def log(self, msg: str):
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        print(f"[{ts}] {msg}")

    def boot(self):
        """Boot all services."""
        self.start_time = datetime.now(timezone.utc)
        self.log("Trading OS booting...")

        # Load strategy registry
        self._boot_registry()

        # Initialize execution engines per symbol
        self._boot_execution()

        # Initialize observability
        self._boot_observability()

        # Initialize online learning
        self._boot_learning()

        self.running = True
        self.log("Trading OS boot complete.")

    def _boot_registry(self):
        """Load strategy versions from disk."""
        from engine.factory.version_manager import get_current, _latest_version
        from engine.coin_registry import default_symbols_usdt

        symbols = default_symbols_usdt(only_with_config=True)
        loaded = 0
        for sym in symbols:
            v = _latest_version(sym)
            if v > 0:
                loaded += 1
        self.services["registry"] = {
            "status": "running",
            "symbols": len(symbols),
            "versioned": loaded,
        }
        self.log(f"Strategy Registry: {loaded}/{len(symbols)} symbols versioned")

    def _boot_execution(self):
        """Initialize execution engines."""
        from engine.core.execution_engine import ExecutionEngine
        from engine.core.state_machine import StateMachine
        from engine.dese import get_threshold
        from engine.factory.version_manager import get_current
        from engine.coin_registry import default_symbols_usdt

        symbols = default_symbols_usdt(only_with_config=True)
        engines = {}
        for sym in symbols:
            current = get_current(sym)
            if current:
                params = current.get("params", {})
                dese_k = float(params.get("dese_threshold", get_threshold(sym)))
                s1 = float(params.get("state1_threshold", 1.0))
                s2 = float(params.get("state2_threshold", 2.0))
                engines[sym] = ExecutionEngine(
                    symbol=sym,
                    dese_threshold=dese_k,
                    state1_threshold=s1,
                    state2_threshold=s2,
                )
        self.services["execution"] = {
            "status": "running",
            "engines": len(engines),
        }
        self.engines = engines
        self.log(f"Execution Engine: {len(engines)} engines initialized")

    def _boot_observability(self):
        """Initialize observability layer."""
        from engine.core.drift_guard import ParityDriftGuard
        from engine.core.explainability import generate_explanation
        self.drift_guard = ParityDriftGuard()
        self.services["observability"] = {"status": "running"}
        self.log("Observability Layer: ready")

    def _boot_learning(self):
        """Initialize online learning services."""
        from engine.stats.collector import compute_daily_summary
        from engine.core.daily_adjuster import run_daily_adjustment
        from engine.core.behavior_model import classify_from_features
        self.services["learning"] = {"status": "running"}
        self.log("Online Learning: ready")

    def status(self) -> dict:
        """Get full system status."""
        return {
            "running": self.running,
            "uptime_s": (datetime.now(timezone.utc) - self.start_time).total_seconds() if self.start_time else 0,
            "services": self.services,
            "drift_summary": self.drift_guard.summary() if hasattr(self, "drift_guard") else {},
        }

    def shutdown(self):
        """Graceful shutdown."""
        self.log("Trading OS shutting down...")
        self.running = False

        # Save drift report
        if hasattr(self, "drift_guard"):
            summary = self.drift_guard.summary()
            report_path = ROOT / "state_live" / "drift_report.json"
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
            self.log(f"Drift report saved: {report_path}")

        # Save status
        status = self.status()
        status_path = ROOT / "state_live" / "os_status.json"
        status_path.write_text(json.dumps(status, indent=2, default=str) + "\n", encoding="utf-8")
        self.log("Trading OS shutdown complete.")


def main():
    """Main entry point."""
    sm = ServiceManager()

    import signal
    def handler(sig, frame):
        sm.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)

    sm.boot()

    # Print status
    status = sm.status()
    print(json.dumps(status, indent=2, default=str))

    # Keep alive
    while sm.running:
        try:
            time.sleep(1)
        except KeyboardInterrupt:
            sm.shutdown()
            break


if __name__ == "__main__":
    main()
