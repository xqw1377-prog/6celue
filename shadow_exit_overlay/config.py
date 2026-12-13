"""冻结配置。哈希覆盖除 config_hash 以外的全部语义字段。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

CONFIG_PATH = Path(__file__).resolve().parent / "config_v1.json"


class ConfigError(ValueError):
    pass


def canonical_hash(doc: dict[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k != "config_hash"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def parse_iso_ms(value: str | None) -> int | None:
    if value is None or value == "":
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ConfigError(f"时间缺少时区: {value}")
    return int(dt.astimezone(timezone.utc).timestamp() * 1000)


@dataclass(frozen=True)
class Config:
    doc: dict[str, Any]
    config_hash: str
    version: str
    rules_frozen_at: str
    rules_frozen_at_ms: int
    commissioned_at: str
    bar_duration_ms: int
    parameters: dict[str, Any]
    collection_started_at: str | None
    forward_effective: bool

    def param(self, key: str) -> Any:
        return self.parameters[key]


def load_config(path: str | Path | None = None) -> Config:
    cfg_path = Path(path) if path else CONFIG_PATH
    doc = json.loads(cfg_path.read_text(encoding="utf-8"))
    if doc.get("schema") != "shadow_exit_overlay_config_v1":
        raise ConfigError("不是 shadow_exit_overlay_config_v1")
    digest = canonical_hash(doc)
    embedded = doc.get("config_hash")
    if embedded is not None and embedded != digest:
        raise ConfigError("config_hash 与内容不一致，拒绝使用被改过的冻结配置")
    frozen_ms = parse_iso_ms(doc["rules_frozen_at"])
    if frozen_ms is None:
        raise ConfigError("rules_frozen_at 缺失")
    params = dict(doc["parameters"])
    if int(params["primary_extra_slippage_bps"]) != 0:
        raise ConfigError("v1 主路径不得编造额外滑点")
    if doc.get("forward_effective") is not False:
        raise ConfigError("配置文件不得宣称 forward 已生效")
    if doc.get("collection_started_at") is not None:
        raise ConfigError("采集开始时间只能由运行者在命令行提供，不能写进冻结文件")
    return Config(
        doc=doc,
        config_hash=digest,
        version=str(doc["version"]),
        rules_frozen_at=str(doc["rules_frozen_at"]),
        rules_frozen_at_ms=frozen_ms,
        commissioned_at=str(doc["commissioned_at"]),
        bar_duration_ms=int(doc["bar_duration_ms"]),
        parameters=params,
        collection_started_at=None,
        forward_effective=False,
    )
