## Hermes 每晚交易复盘（Nightly Trading Review）

### 产物

- 最新：`outputs/hermes_nightly_trading_review/latest.json`
- 历史（带时间戳）：`outputs/hermes_nightly_trading_review/nightly_trading_review_*.json`
- 轻量索引（jsonl）：`state_live/hermes_audit/hermes_nightly_trading_review.jsonl`

### 运行方式

```bash
python scripts/hermes_nightly_trading_review.py --hours 24 --use-llm
```

无 LLM：

```bash
python scripts/hermes_nightly_trading_review.py --hours 24 --no-llm
```

### 关键环境变量

- `V5_STATE_DIR`：state 目录（默认 `state_live`）
- `V5_HERMES_NIGHTLY_USE_LLM`：默认是否启用 LLM（1/0）
- `HERMES_LLM_MODEL`：Hermes 默认模型（建议 `deepseek-v4-pro`）
- `HERMES_LLM_FALLBACK`：模型回退（建议 `deepseek-v4-flash` 或留空）
- `DEEPSEEK_API_KEY` / `DEEPSEEK_BASE_URL`：DeepSeek OpenAI 兼容接口配置

### Redis 落库（可选）

当设置了 `REDIS_URL`（或 `V5_REDIS_URL`）时，脚本会自动写入：

- latest：`archon:review:nightly:latest`
- history：`archon:review:nightly:history`

可用环境变量覆盖：

- `ARCHON_REVIEW_LATEST_KEY`
- `ARCHON_REVIEW_HISTORY_KEY`
- `ARCHON_REVIEW_HISTORY_KEEP`（默认 500）

