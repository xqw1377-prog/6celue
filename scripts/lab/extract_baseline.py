#!/usr/bin/env python3
"""extract_baseline.py — 从混有控制台输出的 baseline 文件里提取 JSON 结果。

用法:
    python scripts/lab/extract_baseline.py outputs/baseline_all_2y.json outputs/baseline_clean.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read_text(path: Path) -> str:
    for enc in ("utf-8-sig", "utf-16", "utf-8"):
        try:
            return path.read_text(encoding=enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return path.read_text(encoding="utf-8", errors="replace")


def extract_json(raw: str) -> dict | None:
    dec = json.JSONDecoder()
    # 从每个 '{' 位置尝试解析，取最大的可解析对象
    best: dict | None = None
    i = 0
    while True:
        i = raw.find("{", i)
        if i < 0:
            break
        try:
            obj, end = dec.raw_decode(raw[i:])
            if isinstance(obj, dict) and (best is None or len(obj) > len(best)):
                best = obj
            i = i + end if isinstance(obj, dict) and len(obj) > 5 else i + 1
        except (json.JSONDecodeError, ValueError):
            i += 1
    return best


def main():
    src = ROOT / sys.argv[1] if len(sys.argv) > 1 else ROOT / "outputs/baseline_all_2y.json"
    dst = ROOT / sys.argv[2] if len(sys.argv) > 2 else ROOT / "outputs/baseline_clean.json"
    obj = extract_json(read_text(src))
    if obj is None:
        print("[ERROR] no JSON object found")
        sys.exit(1)
    dst.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    ks = [k for k in obj if k not in ("summary", "meta")]
    print(f"[OK] {len(ks)} coins -> {dst}")
    if "summary" in obj:
        print(json.dumps(obj["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
