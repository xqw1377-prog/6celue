import re, sys
from pathlib import Path
text = Path("logs/offline_replay_5coin.log").read_text(encoding="utf-16", errors="ignore")
lines = text.splitlines()
keys = [
    "LINKUSDT", "SUIUSDT", "AAVEUSDT", "XMRUSDT", "HYPEUSDT",
    "胜率", "WR", "总盈亏", "回测完成", "win_rate", "profit_factor",
    "total_trades", "coin", "年化", "最大回撤", "累计", "多空",
]
pat = re.compile("|".join(re.escape(k) for k in keys), re.IGNORECASE)
matches = [(i + 1, l) for i, l in enumerate(lines) if pat.search(l)]
print(f"total lines={len(lines)}  matches={len(matches)}")
for i, l in matches[:200]:
    print(f"{i:>5}: {l[:200]}")
