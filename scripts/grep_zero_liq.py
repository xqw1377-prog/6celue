from pathlib import Path
import re

hits_by_symbol: dict[str, int] = {}
total = 0
samples: list[str] = []
for f in sorted(Path("logs").glob("trading_system*.log"), key=lambda p: p.stat().st_mtime, reverse=True)[:3]:
    text = f.read_text(encoding="utf-8", errors="ignore")
    for line in text.splitlines():
        if "ZERO_LIQUIDATION" in line or "margin loss >=" in line:
            total += 1
            m = re.search(r"ZERO_LIQUIDATION\]\s+(\S+)", line)
            if m:
                hits_by_symbol[m.group(1)] = hits_by_symbol.get(m.group(1), 0) + 1
            if len(samples) < 8:
                samples.append(f.name + "  " + line.rstrip()[:300])

print(f"total ZERO_LIQUIDATION events: {total}")
print("by symbol:")
for s, n in sorted(hits_by_symbol.items(), key=lambda x: -x[1]):
    print(f"  {s}: {n}")
print("\nsample lines:")
for s in samples:
    print(s)
