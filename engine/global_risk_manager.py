"""
Global Risk Manager V2 - 动态保证金分配器

核心逻辑：
1. 总池子 = 钱包 × 50%
2. 已用保证金 = 所有持仓的保证金总和
3. 可用 = 总池子 - 已用
4. 每币预算 = 可用 / (24 - 已持仓数)
5. 信心加权：S级×1.5, A级×1.0, B级×0.6
6. 单笔不能超过可用的80%（防止一单抽干）
"""

from __future__ import annotations
import logging
import os
from dataclasses import dataclass
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

TIER_RANK = {"B": 1, "A": 2, "S": 3}

COIN_GRADE_MAP: Dict[str, str] = {
    "SOL": "B2",
    "ETH": "B2",
    "BTC": "C2",
    "ENA": "A1",
    "HYPE": "A1",
    "FET": "B1",
    "ADA": "A2",
    "TAO": "A1",
    "LTC": "B2",
    "OP": "C1",
    "AAVE": "A2",
    "WLD": "C2",
    "ORDI": "B1",
    "RENDER": "C2",
    "SUI": "B1",
    "BCH": "C2",
    "TIA": "C2",
    "XRP": "B1",
    "LINK": "A2",
    "NEAR": "A1",
    "XMR": "B1",
    "AVAX": "C1",
    "BNB": "C1",
    "DOGE": "A2",
}

ALLOCATOR_MULTIPLIER = {"S": 1.0, "A": 0.9, "B": 0.8}

GRADE_TARGET_MULT = {"A1": 1.0, "A2": 0.8, "B1": 0.7, "B2": 0.7, "C1": 0.5, "C2": 0.4}
GRADE_FLOOR_MULT = {"A1": 1.0, "A2": 0.8, "B1": 0.7, "B2": 0.7, "C1": 0.5, "C2": 0.4}
GRADE_CAP_MULT = {"A1": 1.0, "A2": 0.8, "B1": 0.7, "B2": 0.7, "C1": 0.5, "C2": 0.4}
GRADE_MARGIN_MULT = {"A1": 1.0, "A2": 0.8, "B1": 0.7, "B2": 0.7, "C1": 0.5, "C2": 0.4}
GRADE_LEVERAGE_MULT = {"A1": 1.00, "A2": 1.00, "B1": 0.96, "B2": 0.90, "C1": 0.82, "C2": 0.72}


@dataclass(frozen=True)
class StructureProfile:
    name: str
    target_mult: float
    notional_floor: Dict[str, float]
    notional_cap: Dict[str, float]
    margin_floor: Dict[str, float]
    margin_cap: Dict[str, float]
    leverage_cap: Dict[str, float]


STRUCTURE_BUCKET_BY_SYMBOL: Dict[str, str] = {
    "BTC": "ANCHOR",
    "ETH": "ANCHOR",
    "SOL": "ANCHOR",
    "FET": "CORE",
    "OP": "CORE",
    "TAO": "CORE",
    "AAVE": "CORE",
    "SUI": "CORE",
    "LINK": "CORE",
    "BCH": "QUALITY",
    "XLM": "QUALITY",
    "DASH": "QUALITY",
    "XMR": "QUALITY",
    "XRP": "QUALITY",
    "DOGE": "QUALITY",
    "ZEC": "QUALITY",
    "WLD": "QUALITY",
    "NEAR": "QUALITY",
    "BNB": "QUALITY",
    "ATOM": "TACTICAL",
    "AVAX": "TACTICAL",
    "ENJ": "TACTICAL",
}


STRUCTURE_PROFILES: Dict[str, StructureProfile] = {
    "ANCHOR": StructureProfile(
        name="核心承载层",
        target_mult=1.28,
        notional_floor={"S": 7000.0, "A": 4200.0, "B": 1000.0},
        notional_cap={"S": 9000.0, "A": 5600.0, "B": 1750.0},
        margin_floor={"S": 140.0, "A": 105.0, "B": 40.0},
        margin_cap={"S": 180.0, "A": 140.0, "B": 70.0},
        leverage_cap={"S": 50.0, "A": 40.0, "B": 25.0},
    ),
    "CORE": StructureProfile(
        name="次核心增强层",
        target_mult=1.10,
        notional_floor={"S": 5000.0, "A": 3000.0, "B": 1000.0},
        notional_cap={"S": 8500.0, "A": 5600.0, "B": 1500.0},
        margin_floor={"S": 100.0, "A": 75.0, "B": 35.0},
        margin_cap={"S": 170.0, "A": 140.0, "B": 60.0},
        leverage_cap={"S": 50.0, "A": 40.0, "B": 25.0},
    ),
    "QUALITY": StructureProfile(
        name="标准质量层",
        target_mult=0.95,
        notional_floor={"S": 3200.0, "A": 1800.0, "B": 800.0},
        notional_cap={"S": 5600.0, "A": 3600.0, "B": 1400.0},
        margin_floor={"S": 80.0, "A": 55.0, "B": 25.0},
        margin_cap={"S": 140.0, "A": 110.0, "B": 60.0},
        leverage_cap={"S": 40.0, "A": 34.0, "B": 24.0},
    ),
    "TACTICAL": StructureProfile(
        name="战术试错层",
        target_mult=0.68,
        notional_floor={"S": 1800.0, "A": 900.0, "B": 400.0},
        notional_cap={"S": 2800.0, "A": 1400.0, "B": 600.0},
        margin_floor={"S": 45.0, "A": 24.0, "B": 12.0},
        margin_cap={"S": 90.0, "A": 60.0, "B": 35.0},
        leverage_cap={"S": 32.0, "A": 24.0, "B": 18.0},
    ),
}


@dataclass
class CoinPosition:
    """持仓信息"""
    symbol: str
    notional: float      # 名义价值
    margin: float         # 保证金（账户实际扣除的）
    leverage: float      # 杠杆
    omega: float         # 信号强度
    tier: str            # S/A/B
    pnl_r: float = 0.0
    entry_price: float = 0.0
    trend_score: float = 0.0
    alignment_score: float = 0.0
    trend_tag: str = ""


@dataclass
class TrendOverlay:
    score_24h: float = 0.0
    score_7d: float = 0.0
    score_30d: float = 0.0
    total_score: float = 0.0
    alignment_score: float = 0.0
    tier_cap: str = "S"
    notional_scale: float = 1.0
    leverage_cap_scale: float = 1.0
    tag: str = "TREND_OK"
    reason: str = ""


@dataclass
class RiskCheckResult:
    """风控检查结果"""
    approved: bool
    notional: float           # 名义价值
    leverage: float           # 杠杆
    margin: float             # 保证金
    total_notional: float
    total_margin: float
    available_margin: float
    per_coin_budget: float
    reason: str = ""
    tier: str = "A"
    liquidation_symbol: Optional[str] = None  # 需要平仓的币
    trend_score: float = 0.0
    alignment_score: float = 0.0
    trend_tag: str = "TREND_OK"
    trend_notional_scale: float = 1.0
    trend_leverage_cap_scale: float = 1.0


class MarginAllocator:
    """动态保证金分配器"""
    
    def __init__(self, wallet_ratio: float = 0.5, total_slots: int = 24):
        self.wallet_ratio = wallet_ratio      # 50%限制
        self.total_slots = total_slots        # 交易池币种数（用于均分可用保证金）
    
    def calculate(
        self,
        wallet_balance: float,
        active_positions: List[CoinPosition],
        confidence_level: str,
        grade_margin_mult: float = 1.0,
        target_notional: float = 0,
        max_leverage: int = 60
    ) -> RiskCheckResult:
        """
        计算下一笔单子该给多少保证金
        
        Args:
            wallet_balance: 当前钱包余额
            active_positions: 当前所有持仓
            confidence_level: 信心等级 S/A/B
            target_notional: 目标名义价值
            max_leverage: 最大杠杆
        """
        # 1. 计算总池子
        total_pool = wallet_balance * self.wallet_ratio
        
        # 2. 计算当前已用保证金（实打实的占用）
        used_margin = sum(pos.margin for pos in active_positions)
        
        # 3. 计算可用剩余
        available_margin = total_pool - used_margin
        
        if available_margin <= 0:
            return RiskCheckResult(
                approved=False,
                notional=0, leverage=0, margin=0,
                total_notional=0, total_margin=used_margin,
                available_margin=0, per_coin_budget=0,
                reason=f"保证金池已干: Pool={total_pool:.1f}, Used={used_margin:.1f}",
                tier=confidence_level
            )
        
        # 4. 计算剩余坑位
        active_count = len(active_positions)
        remaining_slots = max(self.total_slots - active_count, 1)
        
        # 5. 动态平均分配
        base_budget = available_margin / remaining_slots
        
        # 6. 信心指数加权
        multiplier = ALLOCATOR_MULTIPLIER.get(confidence_level, 1.0)

        gm = float(grade_margin_mult or 1.0)
        if gm <= 0:
            gm = 1.0
        gm = max(0.2, min(2.0, gm))
        
        # 最终保证金预算
        per_coin_budget = base_budget * multiplier * gm
        
        # 7. 安全兜底：单笔不超过可用额度的80%
        per_coin_budget = min(per_coin_budget, available_margin * 0.8)
        
        # 如果预算低于2U，拒绝开仓
        if per_coin_budget < 2.0:
            return RiskCheckResult(
                approved=False,
                notional=0, leverage=0, margin=0,
                total_notional=0, total_margin=used_margin,
                available_margin=available_margin, per_coin_budget=per_coin_budget,
                reason=f"预算太低: {per_coin_budget:.1f}U < 2U",
                tier=confidence_level
            )
        
        # 8. 计算杠杆和名义
        # 使用目标名义或按预算计算
        if target_notional > 0:
            notional = target_notional
        else:
            # 按等级基础名义
            base = 5000 * multiplier
            notional = base
        
        # 杠杆 = 名义 / 保证金
        leverage = notional / per_coin_budget
        leverage = min(leverage, max_leverage)  # 不超过最大杠杆
        leverage = max(1.0, leverage)  # 至少1x
        
        # 重新计算保证金和名义
        margin = per_coin_budget
        notional = margin * leverage
        
        # 单币名义上限检查
        if notional > 10000:
            notional = 10000
            margin = notional / leverage
            leverage = notional / margin
        
        # 再次检查保证金上限（500U）
        if margin > 500:
            margin = 500
            leverage = notional / margin
            leverage = min(leverage, max_leverage)
        
        return RiskCheckResult(
            approved=True,
            notional=notional,
            leverage=leverage,
            margin=margin,
            total_notional=sum(p.notional for p in active_positions) + notional,
            total_margin=used_margin + margin,
            available_margin=available_margin - margin,
            per_coin_budget=per_coin_budget,
            reason=f"通过: Pool={total_pool:.0f}, Used={used_margin:.0f}, Budget={per_coin_budget:.1f}U",
            tier=confidence_level
        )


class GlobalRiskManager:
    """
    全局风险管理器 - 使用MarginAllocator
    """
    
    OMEGA_S = 3.0
    OMEGA_A = 1.25
    SINGLE_MARGIN_MAX = 180.0
    SINGLE_NOTIONAL_MAX = 10000.0
    MAX_LEVERAGE = 60.0
    BASE_SHARE = 4200.0
    
    TIER_MULT = {"S": 1.0, "A": 0.9, "B": 0.8}
    TIER_NOTIONAL_CAP = {"S": 10000.0, "A": 8000.0, "B": 4200.0}
    TIER_MARGIN_CAP = {"S": 180.0, "A": 140.0, "B": 70.0}
    TIER_LEVERAGE_CAP = {"S": 60.0, "A": 50.0, "B": 40.0}
    VOL_ADJ_MIN = 0.8
    VOL_ADJ_MAX = 1.2
    TARGET_ATR_PCT = 0.015
    
    def __init__(self, *, wallet_ratio: float = 0.5, total_slots: int = 24):
        self.wallet_balance: float = 0.0
        self._positions: Dict[str, CoinPosition] = {}
        self._atr_4h: Dict[str, float] = {}
        self._allocator = MarginAllocator(wallet_ratio=float(wallet_ratio or 0.5), total_slots=int(total_slots or 24))

    def set_total_slots(self, total_slots: int) -> None:
        ts = int(total_slots or 0)
        if ts <= 0:
            return
        self._allocator.total_slots = ts
    
    def update_wallet_balance(self, balance: float) -> None:
        self.wallet_balance = max(0, balance)
    
    @property
    def total_margin_budget(self) -> float:
        return self.wallet_balance * self._allocator.wallet_ratio
    
    @property
    def used_margin(self) -> float:
        return sum(p.margin for p in self._positions.values())
    
    @property
    def available_margin(self) -> float:
        return max(0, self.total_margin_budget - self.used_margin)
    
    @property
    def num_positions(self) -> int:
        return len(self._positions)
    
    @property
    def used_notional(self) -> float:
        return sum(p.notional for p in self._positions.values())
    
    def get_tier(self, omega: float) -> str:
        if omega >= self.OMEGA_S:
            return "S"
        elif omega >= self.OMEGA_A:
            return "A"
        return "B"
    
    def get_tier_mult(self, tier: str) -> float:
        return self.TIER_MULT.get(tier, 1.0)

    def get_tier_notional_cap(self, tier: str) -> float:
        return self.TIER_NOTIONAL_CAP.get(tier, self.SINGLE_NOTIONAL_MAX)

    def get_tier_margin_cap(self, tier: str) -> float:
        return self.TIER_MARGIN_CAP.get(tier, self.SINGLE_MARGIN_MAX)

    def get_tier_leverage_cap(self, tier: str) -> float:
        return self.TIER_LEVERAGE_CAP.get(tier, self.MAX_LEVERAGE)

    def get_structure_bucket(self, symbol: str) -> str:
        base_symbol = str(symbol or "").replace("USDT", "").upper()
        return STRUCTURE_BUCKET_BY_SYMBOL.get(base_symbol, "TACTICAL")

    def get_structure_profile(self, symbol: str) -> StructureProfile:
        return STRUCTURE_PROFILES[self.get_structure_bucket(symbol)]

    def get_quality_grade(self, symbol: str) -> str:
        base_symbol = str(symbol or "").replace("USDT", "").upper()
        return COIN_GRADE_MAP.get(base_symbol, "B2")

    def get_grade_target_mult(self, grade: str) -> float:
        return float(GRADE_TARGET_MULT.get(str(grade or "B2").upper(), 1.0))

    def get_grade_floor_mult(self, grade: str) -> float:
        return float(GRADE_FLOOR_MULT.get(str(grade or "B2").upper(), 1.0))

    def get_grade_cap_mult(self, grade: str) -> float:
        return float(GRADE_CAP_MULT.get(str(grade or "B2").upper(), 1.0))

    def get_grade_margin_mult(self, grade: str) -> float:
        return float(GRADE_MARGIN_MULT.get(str(grade or "B2").upper(), 1.0))

    def get_grade_leverage_mult(self, grade: str) -> float:
        return float(GRADE_LEVERAGE_MULT.get(str(grade or "B2").upper(), 1.0))

    def cap_tier(self, original_tier: str, max_tier: str) -> str:
        original = str(original_tier or "B").upper()
        capped = str(max_tier or original or "B").upper()
        if TIER_RANK.get(original, 1) <= TIER_RANK.get(capped, 1):
            return original
        return capped

    def calc_omega_size_factor(self, omega: float, tier: str) -> float:
        omega_val = float(omega or 0.0)
        if tier == "S":
            if omega_val <= self.OMEGA_S:
                return 0.85
            return min(1.10, 0.85 + (omega_val - self.OMEGA_S) * 0.12)
        if tier == "A":
            if omega_val <= self.OMEGA_A:
                return 0.85
            return min(1.00, 0.85 + (omega_val - self.OMEGA_A) * 0.18)
        return 1.0
    
    def update_atr(self, symbol: str, atr: float) -> None:
        self._atr_4h[symbol] = atr
    
    def calc_vol_adj(self, symbol: str, price: float) -> float:
        atr = self._atr_4h.get(symbol, 0.0)
        if atr <= 0 or price <= 0:
            return 1.0
        atr_pct = atr / price
        if atr_pct <= 0:
            return 1.0
        vol_adj = self.TARGET_ATR_PCT / atr_pct
        return min(max(vol_adj, self.VOL_ADJ_MIN), self.VOL_ADJ_MAX)
    
    def check_risk(self, symbol: str, omega: float, price: float, trend_overlay: Optional[TrendOverlay] = None) -> RiskCheckResult:
        """风控检查"""
        # 如果已有该持仓，拒绝
        if symbol in self._positions:
            return RiskCheckResult(
                approved=False,
                notional=0, leverage=0, margin=0,
                total_notional=self.used_notional,
                total_margin=self.used_margin,
                available_margin=self.available_margin,
                per_coin_budget=0,
                reason=f"该币种已有持仓",
                tier=self.get_tier(omega),
                trend_score=float(getattr(trend_overlay, "total_score", 0.0) or 0.0),
                alignment_score=float(getattr(trend_overlay, "alignment_score", 0.0) or 0.0),
                trend_tag=str(getattr(trend_overlay, "tag", "TREND_OK") or "TREND_OK"),
                trend_notional_scale=float(getattr(trend_overlay, "notional_scale", 1.0) or 1.0),
                trend_leverage_cap_scale=float(getattr(trend_overlay, "leverage_cap_scale", 1.0) or 1.0),
            )
        
        # 计算等级和波动率
        base_tier = self.get_tier(omega)
        tier = base_tier
        overlay = trend_overlay or TrendOverlay()
        tier = self.cap_tier(base_tier, overlay.tier_cap)
        structure = self.get_structure_profile(symbol)
        structure_bucket = self.get_structure_bucket(symbol)
        quality_grade = self.get_quality_grade(symbol)
        grade_target_mult = self.get_grade_target_mult(quality_grade)
        grade_floor_mult = self.get_grade_floor_mult(quality_grade)
        grade_cap_mult = self.get_grade_cap_mult(quality_grade)
        grade_margin_mult = self.get_grade_margin_mult(quality_grade)
        grade_leverage_mult = self.get_grade_leverage_mult(quality_grade)
        tier_mult = self.get_tier_mult(tier)
        vol_adj = self.calc_vol_adj(symbol, price)
        omega_adj = self.calc_omega_size_factor(omega, tier)
        
        target_notional = self.BASE_SHARE * tier_mult * vol_adj * omega_adj * structure.target_mult
        target_notional *= grade_target_mult
        target_notional *= max(0.1, float(overlay.notional_scale or 1.0))
        structure_notional_floor = float(structure.notional_floor.get(tier, 0.0) or 0.0) * grade_floor_mult
        structure_notional_cap = float(structure.notional_cap.get(tier, self.SINGLE_NOTIONAL_MAX) or self.SINGLE_NOTIONAL_MAX) * grade_cap_mult
        if tier == "S":
            target_notional = structure_notional_cap
        else:
            target_notional = max(target_notional, structure_notional_floor)
            target_notional = min(target_notional, self.get_tier_notional_cap(tier), structure_notional_cap, self.SINGLE_NOTIONAL_MAX)
        leverage_cap_limit = min(
            self.MAX_LEVERAGE,
            self.get_tier_leverage_cap(tier) * max(0.1, float(overlay.leverage_cap_scale or 1.0)),
            float(structure.leverage_cap.get(tier, self.MAX_LEVERAGE) or self.MAX_LEVERAGE) * grade_leverage_mult,
        )
        
        # 调用分配器
        result = self._allocator.calculate(
            wallet_balance=self.wallet_balance,
            active_positions=list(self._positions.values()),
            confidence_level=tier,
            grade_margin_mult=grade_margin_mult,
            target_notional=target_notional,
            max_leverage=int(max(1.0, leverage_cap_limit))
        )

        result.tier = tier
        result.trend_score = float(overlay.total_score or 0.0)
        result.alignment_score = float(overlay.alignment_score or 0.0)
        result.trend_tag = str(overlay.tag or "TREND_OK")
        result.trend_notional_scale = float(overlay.notional_scale or 1.0)
        result.trend_leverage_cap_scale = float(overlay.leverage_cap_scale or 1.0)

        if result.approved:
            leverage_cap = leverage_cap_limit
            margin_cap = min(
                self.SINGLE_MARGIN_MAX,
                self.get_tier_margin_cap(tier),
                float(structure.margin_cap.get(tier, self.SINGLE_MARGIN_MAX) or self.SINGLE_MARGIN_MAX) * grade_margin_mult,
            )
            margin_floor = min(
                margin_cap,
                float(structure.margin_floor.get(tier, 0.0) or 0.0) * grade_margin_mult,
            )
            notional_cap = min(
                self.SINGLE_NOTIONAL_MAX,
                self.get_tier_notional_cap(tier),
                structure_notional_cap,
            )
            desired_notional = min(float(target_notional or 0.0), notional_cap)
            strong_trend_note = ""
            try:
                align_thr = float(os.environ.get("STRONG_TREND_ALIGN_THR", "60") or 60.0)
                lev_cap_thr = float(os.environ.get("STRONG_TREND_LEV_CAP", "25") or 25.0)
                is_strong_trend = abs(float(result.alignment_score or 0.0)) >= align_thr and str(result.trend_tag or "").upper().startswith("TREND")
                if is_strong_trend and lev_cap_thr > 0 and float(result.per_coin_budget or 0.0) > 0:
                    implied_lev = desired_notional / max(float(result.per_coin_budget or 0.0), 1e-9)
                    hard_cap = min(float(leverage_cap), float(lev_cap_thr))
                    if implied_lev > hard_cap:
                        desired_notional = min(desired_notional, float(result.per_coin_budget or 0.0) * hard_cap)
                        leverage_cap = hard_cap
                        strong_trend_note = f", strong_trend_lev_cap={hard_cap:.0f}, implied_lev={implied_lev:.1f}"
            except Exception:
                pass
            result.leverage = min(float(result.leverage or 0.0), leverage_cap)
            if result.leverage <= 0:
                result.approved = False
                result.reason = f"杠杆无效: tier={tier}"
                return result
            result.margin = min(float(result.margin or 0.0), margin_cap)
            if margin_floor > 0 and self.available_margin >= margin_floor:
                result.margin = max(result.margin, margin_floor)
                result.margin = min(result.margin, margin_cap, self.available_margin)
            if desired_notional > 0 and result.leverage > 0:
                required_margin_for_target = desired_notional / result.leverage
                result.margin = max(result.margin, required_margin_for_target)
                result.margin = min(result.margin, margin_cap, self.available_margin)
            if desired_notional > 0 and result.margin > 0:
                required_leverage_for_target = desired_notional / result.margin
                result.leverage = max(result.leverage, required_leverage_for_target)
                result.leverage = min(result.leverage, leverage_cap)
            result.notional = min(float(result.notional or 0.0), notional_cap, result.margin * result.leverage)
            result.total_notional = self.used_notional + result.notional
            result.total_margin = self.used_margin + result.margin
            result.available_margin = max(0.0, self.available_margin - result.margin)
            result.reason = (
                f"通过: structure={structure_bucket}/{structure.name}, grade={quality_grade}, tier={tier}, base_tier={base_tier}, omega={float(omega or 0.0):.2f}, "
                f"vol_adj={vol_adj:.2f}, omega_adj={omega_adj:.2f}, "
                f"trend_tag={result.trend_tag}, trend_score={result.trend_score:.1f}, alignment={result.alignment_score:.1f}, "
                f"trend_notional_scale={result.trend_notional_scale:.2f}, grade_target_mult={grade_target_mult:.2f}, grade_cap_mult={grade_cap_mult:.2f}, target_notional={desired_notional:.0f}, floor_notional={structure_notional_floor:.0f}, cap_notional={notional_cap:.0f}, floor_margin={margin_floor:.1f}, cap_margin={margin_cap:.1f}"
                f"{strong_trend_note}"
            )
        
        # 如果预算不足但有持仓，进行末位淘汰
        if not result.approved and self._positions:
            # 找收益率最低的持仓
            worst_symbol = None
            worst_pnl_r = float('inf')
            for sym, pos in self._positions.items():
                if pos.pnl_r < worst_pnl_r:
                    worst_pnl_r = pos.pnl_r
                    worst_symbol = sym
            
            if worst_symbol:
                logger.info(f"[GRM] 末位淘汰: {worst_symbol} (pnl_r={worst_pnl_r:.2f})")
                result.liquidation_symbol = worst_symbol
        
        return result
    
    def add_position(self, position: CoinPosition) -> bool:
        if position.symbol in self._positions:
            logger.warning(f"[GRM] 拒绝添加 {position.symbol}: 已存在持仓")
            return False
        
        self._positions[position.symbol] = position
        logger.info(
            f"[GRM] 添加 {position.symbol}: notional={position.notional:.0f}, margin={position.margin:.1f}, "
            f"used_margin={self.used_margin:.1f}, available={self.available_margin:.1f}"
        )
        return True
    
    def remove_position(self, symbol: str) -> None:
        if symbol in self._positions:
            del self._positions[symbol]
            logger.info(f"[GRM] 移除 {symbol}: used_margin={self.used_margin:.1f}")
    
    def update_position_pnl(self, symbol: str, pnl_r: float) -> None:
        if symbol in self._positions:
            self._positions[symbol].pnl_r = pnl_r
    
    def get_risk_summary(self) -> dict:
        return {
            "wallet_balance": self.wallet_balance,
            "total_margin_budget": self.total_margin_budget,
            "used_margin": self.used_margin,
            "available_margin": self.available_margin,
            "used_notional": self.used_notional,
            "num_positions": self.num_positions,
            "positions": {
                sym: {
                    "notional": p.notional,
                    "margin": p.margin,
                    "leverage": p.leverage,
                    "tier": p.tier,
                    "pnl_r": p.pnl_r,
                    "trend_score": p.trend_score,
                    "alignment_score": p.alignment_score,
                    "trend_tag": p.trend_tag,
                }
                for sym, p in self._positions.items()
            }
        }
    
    def reset(self) -> None:
        self._positions.clear()
        logger.info("[GRM] 已重置所有持仓")


# 全局单例
_global_manager: Optional[GlobalRiskManager] = None


def get_global_risk_manager() -> GlobalRiskManager:
    global _global_manager
    if _global_manager is None:
        _global_manager = GlobalRiskManager()
    return _global_manager


def init_global_risk_manager(*, total_slots: int | None = None) -> GlobalRiskManager:
    global _global_manager
    ts = int(total_slots or 0)
    if ts <= 0:
        ts = 24
    _global_manager = GlobalRiskManager(wallet_ratio=0.5, total_slots=ts)
    logger.info("[GRM V2] 初始化: Pool=钱包×50%%, Slots=%d, Tier(S/A/B)=1.0/0.9/0.8", ts)
    return _global_manager
