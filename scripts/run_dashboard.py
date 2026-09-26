from __future__ import annotations

import platform
import sys


def main(argv: list[str]) -> int:
    platform._wmi = None  # type: ignore[attr-defined]
    from streamlit.web import cli as stcli

    sys.argv = ["streamlit", "run", "dashboard/app.py"] + argv
    return int(stcli.main() or 0)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

