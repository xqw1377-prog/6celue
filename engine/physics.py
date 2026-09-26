"""
κ/Ω 物理层 — SingularityPhysics (自包含, 无外部依赖)

κ (kappa): 过去 window_size 根 3M K 内, Σ|Δclose-open| / Σvolume (单位成交量位移密度)
Ω (omega): 当前根实际位移 / 理论位移, 理论位移 = volume × κ

来源: qidianyanzheng/core/physics_engine.py
"""

from __future__ import annotations

import os

import polars as pl

# 真空奇点 Ω 下限 (可通过环境变量覆盖)
OMEGA_VACUUM_TRUTH: float = float(os.environ.get("OMEGA_VACUUM_TRUTH", "2.8") or 2.8)

# 绞肉机 Ω 上限 (可通过环境变量覆盖)
GRINDER_OMEGA_MAX: float = float(os.environ.get("GRINDER_OMEGA_MAX", "0.4") or 0.4)


class SingularityPhysics:
    """
    默认 window_size=480: 24h × (60/3) = 480 根 3M K, 对应日锚窗口。
    """

    def __init__(self, window_size: int = 480) -> None:
        self.window_size = window_size

    def _amp_expr(self) -> pl.Expr:
        return (pl.col("close").cast(pl.Float64) - pl.col("open").cast(pl.Float64)).abs()

    def _vol_expr(self) -> pl.Expr:
        return pl.col("volume").cast(pl.Float64)

    def calculate_kappa(self, df: pl.DataFrame) -> pl.Series:
        """计算位移常数 κ: rolling Σ|实体| / rolling Σvolume"""
        self._require_ohlcv(df)
        amp = self._amp_expr()
        vol = self._vol_expr()
        num = amp.rolling_sum(window_size=self.window_size, min_periods=self.window_size)
        den = vol.rolling_sum(window_size=self.window_size, min_periods=self.window_size)
        kappa = pl.when(den != 0).then(num / den).otherwise(None).alias("kappa")
        return df.select(kappa).to_series()

    def get_resistance_omega(self, df: pl.DataFrame, kappa: pl.Series) -> pl.Series:
        """计算阻力系数 Ω: 实际位移 / (volume × κ)"""
        self._require_ohlcv(df)
        if len(kappa) != len(df):
            raise ValueError("kappa 与 df 行数不一致")
        tmp = df.with_columns(kappa.alias("_kappa"))
        act = self._amp_expr()
        theo = self._vol_expr() * pl.col("_kappa")
        omega = (
            pl.when(theo.is_not_null() & (theo != 0))
            .then(act / theo)
            .otherwise(None)
            .alias("omega")
        )
        return tmp.select(omega).to_series()

    def enrich(self, df: pl.DataFrame) -> pl.DataFrame:
        """一次性写入 displacement、kappa、omega 列"""
        self._require_ohlcv(df)
        amp = self._amp_expr()
        vol = self._vol_expr()
        num = amp.rolling_sum(window_size=self.window_size, min_periods=self.window_size)
        den = vol.rolling_sum(window_size=self.window_size, min_periods=self.window_size)
        kappa = pl.when(den != 0).then(num / den).otherwise(None)
        theo = vol * kappa
        omega = pl.when(theo.is_not_null() & (theo != 0)).then(amp / theo).otherwise(None)
        return df.with_columns(
            [
                amp.alias("displacement"),
                kappa.alias("kappa"),
                omega.alias("omega"),
            ]
        )

    @staticmethod
    def _require_ohlcv(df: pl.DataFrame) -> None:
        for c in ("open", "close", "volume"):
            if c not in df.columns:
                raise ValueError(f"缺少列 {c!r}, 当前列: {df.columns}")
