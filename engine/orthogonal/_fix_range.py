from pathlib import Path
p = Path(r"C:\Users\xqw13\6celue_v5\engine\live\kline_warmup.py")
t = p.read_text(encoding="utf-8")
old = '    if start_ms is not None and "startTime" in names:\n        kwargs["startTime"] = int(start_ms)\n'
new = '    if start_ms is not None:\n        if "startTime" not in names:\n            return []\n        kwargs["startTime"] = int(start_ms)\n'
if old not in t:
    raise SystemExit("pattern missing")
p.write_text(t.replace(old, new, 1), encoding="utf-8")
print("patched ranged skip")
