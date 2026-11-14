"""源文件清单。commit、tree、配置语义哈希、文件字节哈希、gzip 产物哈希各记各的。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PACKAGE_DIRS = ("shadow_exit_overlay", "tests/shadow_exit_overlay")
EXCLUDED = {"shadow_exit_overlay/SOURCE_MANIFEST.json"}
MANIFEST_PATH = ROOT / "shadow_exit_overlay" / "SOURCE_MANIFEST.json"


def file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_files() -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for rel_root in PACKAGE_DIRS:
        base = ROOT / rel_root
        for path in sorted(base.rglob("*")):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            rel = path.relative_to(ROOT).as_posix()
            if rel in EXCLUDED:
                continue
            rows.append({"path": rel, "sha256": file_sha256(path)})
    return rows


def build_manifest() -> dict[str, Any]:
    from shadow_exit_overlay.config import load_config

    config = load_config()
    config_path = ROOT / "shadow_exit_overlay" / "config_v1.json"
    config_file_sha256 = file_sha256(config_path)
    return {
        "schema": "shadow_exit_overlay_source_manifest_v1",
        "purpose": "逐文件 SHA-256。git commit、git tree、配置语义哈希、配置文件字节哈希、gzip 产物哈希是不同对象，不要求相等。",
        "git_commit": None,
        "git_tree": None,
        "archive_sha256": None,
        "archive_sha256_note": "gzip 哈希只写在压缩包旁边的 ARCHIVE_RECORD.json。写进被打包的文件会改变压缩包字节。",
        "config_semantic_hash": config.config_hash,
        "config_file_sha256": config_file_sha256,
        "config_hash_note": "config_semantic_hash 是去掉 config_hash 字段后的规范 JSON。config_file_sha256 是 config_v1.json 原始字节。二者不相等。",
        "collection_started_at": None,
        "forward_effective": False,
        "parameters_changed_in_this_manifest": False,
        "excluded_from_file_list": sorted(EXCLUDED),
        "files": source_files(),
    }


def write_manifest(path: Path | None = None) -> dict[str, Any]:
    payload = build_manifest()
    target = path or MANIFEST_PATH
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return payload
