import json, os, ctypes
from pathlib import Path
pid = 102640
alive = False
try:
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)
    if h:
        alive = True
        k.CloseHandle(h)
except Exception as e:
    print("proc_err", e)
print("pid_alive", alive)
os.system(f"tasklist /FI \"PID eq {pid}\" /FO LIST")
p = Path(r"C:\Users\xqw13\6celue_v5\state_live\portfolio_regime_last.json")
print("portfolio_exists", p.exists())
if p.exists():
    d = json.loads(p.read_text(encoding="utf-8"))
    print("portfolio_regime", d.get("portfolio_regime"))
    print("portfolio_engine", d.get("portfolio_engine"))
    print("raw_regime", d.get("raw_regime"))
    print("reason_codes", d.get("reason_codes"))
