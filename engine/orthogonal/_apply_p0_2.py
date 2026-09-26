"""Patch htf_structure.py and runtime.py"""
from __future__ import annotations
from pathlib import Path
import sys

ROOT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()


def must_replace(path: Path, old: str, new: str) -> None:
    t = path.read_text(encoding="utf-8")
    if old not in t:
        raise SystemExit(f"MISSING in {path}:\n{old[:220]!r}")
    path.write_text(t.replace(old, new, 1), encoding="utf-8")
    print("patched", path)


p = ROOT / "engine" / "htf_structure.py"
must_replace(
    p,
    "    max_gap_bars_4h: int = 0\n    contiguous_4h: bool = True\n",
    "    max_gap_bars_4h: int = 0\n    contiguous_4h: bool = True\n"
    "    window_4h_ok: bool = False\n    window_8h_ok: bool = False\n"
    "    expected_3m_4h: int = 0\n    actual_3m_4h: int = 0\n"
    "    expected_3m_8h: int = 0\n    actual_3m_8h: int = 0\n"
    "    gap_count_4h: int = 0\n    gap_count_8h: int = 0\n"
    "    window_start_4h: int = 0\n    window_end_4h: int = 0\n"
    "    latest_completed_ts: int = 0\n",
)
must_replace(
    p,
    "        self._cur_4h_key: int | None = None\n        self._cur_4h: list[float] | None = None  # o,h,l,c\n",
    "        self._cur_4h_key: int | None = None\n        self._cur_4h: list[float] | None = None  # o,h,l,c\n"
    "        self._cur_4h_opens: list[int] = []\n",
)
must_replace(
    p,
    "        if self._cur_4h_key is None:\n            self._cur_4h_key = key\n            self._cur_4h = [o, h, lo, c]\n        elif key != self._cur_4h_key:\n            self._finalize_4h(self._cur_4h)\n            self._cur_4h_key = key\n            self._cur_4h = [o, h, lo, c]\n        else:\n            b = self._cur_4h\n            assert b is not None\n            b[1] = max(b[1], h)\n            b[2] = min(b[2], lo)\n            b[3] = c\n        return self.snapshot()\n",
    "        if self._cur_4h_key is None:\n            self._cur_4h_key = key\n            self._cur_4h = [o, h, lo, c]\n            self._cur_4h_opens = [ts] if ts > 0 else []\n        elif key != self._cur_4h_key:\n            if self._bucket_4h_valid(self._cur_4h_key, self._cur_4h_opens):\n                self._finalize_4h(self._cur_4h)\n            self._cur_4h_key = key\n            self._cur_4h = [o, h, lo, c]\n            self._cur_4h_opens = [ts] if ts > 0 else []\n        else:\n            b = self._cur_4h\n            assert b is not None\n            b[1] = max(b[1], h)\n            b[2] = min(b[2], lo)\n            b[3] = c\n            if ts > 0:\n                self._cur_4h_opens.append(ts)\n        return self.snapshot()\n",
)
must_replace(
    p,
    "    def _finalize_4h(self, bar: list[float] | None) -> None:\n",
    "    def reset(self) -> None:\n        self.__init__()\n\n"
    "    def rebuild_from_klines(self, klines: list) -> None:\n        self.reset()\n        for k in klines or []:\n            self.on_bar(\n                timestamp=(k or {}).get(\"timestamp\", 0),\n                open_=(k or {}).get(\"open\", 0.0),\n                high=(k or {}).get(\"high\", 0.0),\n                low=(k or {}).get(\"low\", 0.0),\n                close=(k or {}).get(\"close\", 0.0),\n                volume=(k or {}).get(\"volume\", 0.0),\n            )\n\n"
    "    def _bucket_4h_valid(self, key: int | None, opens: list[int]) -> bool:\n        \"\"\"A synthesized 4h bar is invalid if any 3m hole exists in its interval.\"\"\"\n        if key is None:\n            return False\n        have = {int(t) for t in opens if int(t or 0) > 0}\n        if not have:\n            return False\n        start = int(key) * TF_4H_MS\n        expected = [start + i * 180_000 for i in range(80)]\n        if any(t % 180_000 == 0 for t in have):\n            return all(o in have for o in expected)\n        return False\n\n"
    "    def _finalize_4h(self, bar: list[float] | None) -> None:\n",
)
must_replace(
    p,
    "        if n >= BARS_3M_8H + 1:\n            p0 = self._closes[-(BARS_3M_8H + 1)][1]\n            if p0 > 0 and p1 > 0:\n                ret_8h = p1 / p0 - 1.0\n        if n >= BARS_3M_4H + 1:\n            p0 = self._closes[-(BARS_3M_4H + 1)][1]\n            if p0 > 0 and p1 > 0:\n                ret_4h = p1 / p0 - 1.0\n",
    "        from engine.orthogonal.coverage import WIN_4H_MS, WIN_8H_MS, window_return\n"
    "        r4, rep4 = window_return(self._closes, window_ms=WIN_4H_MS)\n"
    "        r8, rep8 = window_return(self._closes, window_ms=WIN_8H_MS)\n"
    "        if r4 is not None:\n            ret_4h = r4\n        if r8 is not None:\n            ret_8h = r8\n",
)
must_replace(
    p,
    "        contig, last_ts, max_gap = near_window_contiguous(self._closes)\n        return HtfSnapshot(\n",
    "        contig, last_ts, max_gap = near_window_contiguous(self._closes)\n"
    "        contig = bool(contig and getattr(rep4, \"ok\", False))\n"
    "        return HtfSnapshot(\n",
)
must_replace(
    p,
    "            max_gap_bars_4h=int(max_gap or 0),\n            contiguous_4h=bool(contig),\n        )\n",
    "            max_gap_bars_4h=int(max(max_gap or 0, getattr(rep4, \"largest_gap\", 0) or 0)),\n"
    "            contiguous_4h=bool(contig),\n"
    "            window_4h_ok=bool(getattr(rep4, \"ok\", False)),\n"
    "            window_8h_ok=bool(getattr(rep8, \"ok\", False)),\n"
    "            expected_3m_4h=int(getattr(rep4, \"expected_bars\", 0) or 0),\n"
    "            actual_3m_4h=int(getattr(rep4, \"actual_bars\", 0) or 0),\n"
    "            expected_3m_8h=int(getattr(rep8, \"expected_bars\", 0) or 0),\n"
    "            actual_3m_8h=int(getattr(rep8, \"actual_bars\", 0) or 0),\n"
    "            gap_count_4h=int(getattr(rep4, \"gap_count\", 0) or 0),\n"
    "            gap_count_8h=int(getattr(rep8, \"gap_count\", 0) or 0),\n"
    "            window_start_4h=int(getattr(rep4, \"window_start\", 0) or 0),\n"
    "            window_end_4h=int(getattr(rep4, \"window_end\", 0) or 0),\n"
    "            latest_completed_ts=int(getattr(rep4, \"latest_completed_ts\", 0) or last_ts or 0),\n"
    "        )\n",
)

print("htf patched")

# --- runtime ---
p = ROOT / "engine" / "orthogonal" / "runtime.py"
print("htf patched")
