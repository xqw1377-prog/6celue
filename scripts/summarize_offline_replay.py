"""Summarize run_v5.py --json output captured in logs/offline_replay_5coin.log."""
import json
from pathlib import Path

LOG = Path("logs/offline_replay_5coin.log")
ENCODING = "utf-16"


def _extract_all_json(text: str) -> list[dict]:
    """Extract all top-level JSON objects from text."""
    out: list[dict] = []
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            continue
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                blob = text[start : i + 1]
                try:
                    out.append(json.loads(blob))
                except Exception:
                    pass
                start = -1
    return out


def main() -> None:
    text = LOG.read_text(encoding=ENCODING, errors="ignore")
    i = text.find("{")
    d = json.loads(text[i:])
    print(f"{'coin':<6} {'n':>6} {'yrs':>6} {'wr%':>6} {'pf':>6} {'ann%':>7} {'dd%':>6} {'maxCL':>6}")
    print("-" * 60)
    for c, r in d.items():
        print(
            f"{c:<6} {r['n_trades']:>6} {r['years']:>6.2f} "
            f"{r['wr']*100:>6.2f} {r['pf']:>6.2f} "
            f"{r['ann_pct']:>7.2f} {r['dd_pct']:>6.2f} {r['max_cl']:>6}"
        )


if __name__ == "__main__":
    main()
