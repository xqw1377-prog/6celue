"""
V5 策略引擎 — 六币种合约量化交易

V5 多维精调优化: 出场4D + 信号5D + confirm_bars/max_hold 微调。
在 V4 含成本引擎基础上, 针对年化+20%/胜率+3% 双目标搜索最优参数。

模块:
  physics  — κ/Ω 物理层 (SingularityPhysics)
  backtest — Numba JIT 回测引擎 + 信号生成 + 指标计算
  trader   — V4LiveTrader 实时交易引擎 (支持 confirm_bars)
"""
