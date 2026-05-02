import sys
from pathlib import Path

_ROOT = Path(r'C:\Users\xqw13\6celue_v5')
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
for _p in list(sys.path):
    try:
        if not _p:
            continue
        try:
            if Path(_p).absolute() == _ROOT:
                continue
        except Exception:
            pass
        rp = str(Path(_p).resolve()).lower()
        if "\\6celue_v5" in rp:
            sys.path.remove(_p)
    except Exception:
        pass

print('sys.path:', sys.path)
import dotenv
print('dotenv imported successfully')
