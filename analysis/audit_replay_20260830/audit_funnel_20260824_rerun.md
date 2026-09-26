# 08-24 唯一 signal_id 同窗漏斗回放（P2 准备版，结论待网络稳定后复核）

- 窗口: 2026-08-24 00:00 → 2026-08-25 00:00 CST
- 事件: execution=6339 regime_trace=6231 cap_shadow=0
- 实盘事实: ORDER_SUBMITTED=0, INTENT_CREATED=0, CONFIRMED(unique sid)=0

## 1. Gate 拦截分布（事件级；(symbol,bar) 聚合后按原因）

-    62  Orthogonal_ENTRY_GATE
-    27  BlockedByRegimeOverlay:CONSERVATIVE
-     3  OpenQuality:FlatBlockTierB
-     2  OpenQuality:TierBOmegaTooLow(1.29<1.50)
-     1  OpenQuality:TierBOmegaTooLow(1.24<1.50)
-     1  OpenQuality:TierBOmegaTooLow(1.06<1.50)
-     1  OpenQuality:TierBOmegaTooLow(1.31<1.50)
-     1  OpenQuality:TierBOmegaTooLow(1.21<1.50)
-     1  OpenQuality:FlatOmegaTooLow(1.48<2.00)
-     1  OpenQuality:TierBOmegaTooLow(1.11<1.50)
-     1  OpenQuality:FlatOmegaTooLow(1.37<2.00)
-     1  OpenQuality:TierBOmegaTooLow(1.39<1.50)
-     1  OpenQuality:TierBOmegaTooLow(1.28<1.50)
-     1  OpenQuality:ExtremeMomentumCT(mom=+3.7%,omega=2.29<3.50,side=SHORT)
-     1  OpenQuality:TierBOmegaTooLow(1.00<1.50)
-     1  OpenQuality:ExtremeMomentumCT(mom=+3.6%,omega=1.79<3.50,side=SHORT)
-     1  OpenQuality:ExtremeMomentumCT(mom=+3.6%,omega=2.21<3.50,side=SHORT)
-     1  OpenQuality:ExtremeMomentumCT(mom=+3.4%,omega=2.52<3.50,side=SHORT)

## 2. CONSERVATIVE(RegimeOverlay) 时间线与占比

- CONSERVATIVE 总时长占比: 26.7%（注意：当日 ref 仍是 AAVEUSDT，修复前数据）
- 翻转窗口（起、止、状态）:
  - 00:00:00 → 00:54:34  conservative=0
  - 00:54:34 → 01:06:46  conservative=1
  - 01:06:46 → 01:34:44  conservative=0
  - 01:34:44 → 01:37:08  conservative=1
  - 01:37:08 → 01:51:42  conservative=0
  - 01:51:42 → 01:57:26  conservative=1
  - 01:57:26 → 02:00:23  conservative=0
  - 02:00:23 → 02:12:54  conservative=1
  - 02:12:54 → 02:27:32  conservative=0
  - 02:27:32 → 02:40:00  conservative=1
  - 02:40:00 → 03:27:23  conservative=0
  - 03:27:23 → 03:31:46  conservative=1
  - 03:31:46 → 03:48:43  conservative=0
  - 03:48:43 → 04:00:50  conservative=1
  - 04:00:50 → 04:12:31  conservative=0
  - 04:12:31 → 04:24:18  conservative=1
  - 04:24:18 → 04:32:15  conservative=0
  - 04:32:15 → 04:44:48  conservative=1
  - 04:44:48 → 05:13:17  conservative=0
  - 05:13:17 → 05:23:03  conservative=1
  - 05:23:03 → 05:29:57  conservative=0
  - 05:29:57 → 05:31:38  conservative=1
  - 05:31:38 → 05:34:31  conservative=0
  - 05:34:31 → 05:41:08  conservative=1
  - 05:41:08 → 06:27:25  conservative=0
  - 06:27:25 → 06:50:53  conservative=1
  - 06:50:53 → 07:31:12  conservative=0
  - 07:31:12 → 07:43:45  conservative=1
  - 07:43:45 → 08:30:16  conservative=0
  - 08:30:16 → 08:43:14  conservative=1
  - 08:43:14 → 09:39:56  conservative=0
  - 09:39:56 → 09:56:58  conservative=1
  - 09:56:58 → 09:58:04  conservative=0
  - 09:58:04 → 09:58:15  conservative=1
  - 09:58:15 → 11:10:57  conservative=0
  - 11:10:57 → 11:44:24  conservative=1
  - 11:44:24 → 12:27:37  conservative=0
  - 12:27:37 → 12:51:47  conservative=1
  - 12:51:47 → 13:24:42  conservative=0
  - 13:24:42 → 13:36:56  conservative=1

## 3. CONSERVATIVE 边际拦截（去掉它还会不会被别的拦）

- RegimeOverlay 拦截事件 27 次；其中同 (symbol,bar) 无其它拦截原因的 **纯边际拦截 = 27**（这些是「若无 CONSERVATIVE 就会进下一道闸」的候选）
- 注意：纯边际 ≠ 会成交，还需通过 OpenQuality/仓位上限/下单

## 4. ExtremeMomentumCT 复核（parquet 24-bar 动量，%）

| symbol | mom_max | mom_p95 | mom_last |
|---|---|---|---|

- 判据：mom>=3.4% 且逆势 SHORT 需 omega>=3.5；上表可核对当日是否有币实际动量不足却被拦/或动量确实高

## 5. PortfolioRegime / engine 分布（capital shadow 采样）

- engine_source: {}
- regime: {}

## 6. 结论占位

- [ ] parquet 与实盘 3m bar 无缺口（网络稳定后核对）
- [ ] PortfolioRegime 判 RANGE 是否正确（重放 breadth/confirm）
- [ ] MR 触边数 / omega 通过数（重放 MR kernel）
- [ ] ExtremeMomentumCT 拒绝合理性（对照第 4 节）
- [ ] CONSERVATIVE 边际拦截（第 3 节）是否改变最终 Intent 数
- [ ] 最终应产生多少 Intent（全链重放后填写）