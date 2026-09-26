"""Production Trading OS - Startup script.

Usage:
    python engine/production/start.py          # Boot all services
    python engine/production/start.py --status # Check status
    python engine/production/start.py --shutdown # Graceful shutdown
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def cmd_boot():
    """Boot the Trading OS."""
    from engine.production.service_manager import ServiceManager
    sm = ServiceManager()
    sm.boot()
    print(json.dumps(sm.status(), indent=2, default=str))
    return sm


def cmd_status():
    """Check current status."""
    status_path = ROOT / "state_live" / "os_status.json"
    if status_path.exists():
        data = json.loads(status_path.read_text(encoding="utf-8"))
        print(json.dumps(data, indent=2, default=str))
    else:
        print("No status file found. System may not be running.")


def cmd_shutdown():
    """Signal graceful shutdown."""
    pid_path = ROOT / "state_live" / "pids" / "trading_os.pid"
    if pid_path.exists():
        pid = int(pid_path.read_text().strip())
        try:
            os.kill(pid, 15)  # SIGTERM
            print(f"Sent SIGTERM to PID {pid}")
        except ProcessLookupError:
            print(f"Process {pid} not found")
    else:
        print("No PID file found.")


def main():
    parser = argparse.ArgumentParser(description="Trading OS Control")
    parser.add_argument("--status", action="store_true", help="Check status")
    parser.add_argument("--shutdown", action="store_true", help="Graceful shutdown")
    args = parser.parse_args()

    if args.status:
        cmd_status()
    elif args.shutdown:
        cmd_shutdown()
    else:
        sm = cmd_boot()
        # Write PID
        pid_dir = ROOT / "state_live" / "pids"
        pid_dir.mkdir(parents=True, exist_ok=True)
        (pid_dir / "trading_os.pid").write_text(str(os.getpid()))

        # Keep alive
        import signal
        import time

        def handler(sig, frame):
            sm.shutdown()
            sys.exit(0)

        signal.signal(signal.SIGINT, handler)
        signal.signal(signal.SIGTERM, handler)

        while sm.running:
            try:
                time.sleep(1)
            except KeyboardInterrupt:
                sm.shutdown()
                break


if __name__ == "__main__":
    main()
