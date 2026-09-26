"""BOM-tolerant JSON helpers for state/config files."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _decode_json_bytes(raw: bytes) -> Any:
    # PowerShell / some Windows writers may prepend multiple UTF-8 BOMs.
    while raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    text = raw.decode("utf-8")
    while text.startswith("\ufeff"):
        text = text[1:]
    return json.loads(text)


def load_json(path: Path | str) -> Any:
    """Load JSON, stripping any number of leading UTF-8 BOMs."""
    return _decode_json_bytes(Path(path).read_bytes())


def load_json_dict(path: Path | str, default: dict[str, Any] | None = None) -> dict[str, Any]:
    """Load JSON object; return default (or {}) on missing/invalid/non-dict."""
    p = Path(path)
    if not p.exists():
        return {} if default is None else default
    try:
        obj = load_json(p)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return {} if default is None else default


def dump_json(path: Path | str, payload: Any, *, indent: int = 2) -> None:
    """Write JSON without BOM (utf-8, no signature)."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=indent) + "\n"
    p.write_text(text, encoding="utf-8")
