"""
AB 实验框架 — 支持参数对比实验

功能:
- 定义实验组 (Group_Alpha_V5 = 当前12币种V5配置)
- 创建B组 (修改单个/多个参数)
- 实时对比A/B组的收益回撤比、胜率、盈亏比
- 人工确认后才会切换到B组参数

用法:
    manager = ExperimentManager()
    manager.create_experiment(
        name="AAVE止损调窄",
        symbol="AAVEUSDT",
        param_changes={"atr_sl_multiplier": 7.0},  # 原值8.0
    )
    # B组在shadow模式下运行，不影响A组实盘
    # 达标后人工确认切换
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

CONFIG_DIR = Path("config/strategies")
EXPERIMENT_DIR = Path("data/experiments")


@dataclass
class ExperimentMetrics:
    """实验组的实时指标。"""
    trades: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl: float = 0.0
    max_drawdown: float = 0.0
    peak_equity: float = 0.0
    win_rate: float = 0.0
    profit_factor: float = 0.0
    r_dd_ratio: float = 0.0       # 收益回撤比
    avg_r: float = 0.0            # 平均R倍数
    gross_profit: float = 0.0
    gross_loss: float = 0.0
    last_updated: float = 0.0

    def record_trade(self, pnl: float) -> None:
        """记录一笔交易结果。"""
        self.trades += 1
        self.total_pnl += pnl
        if pnl >= 0:
            self.wins += 1
            self.gross_profit += pnl
        else:
            self.losses += 1
            self.gross_loss += abs(pnl)

        # 更新回撤
        if self.total_pnl > self.peak_equity:
            self.peak_equity = self.total_pnl
        dd = self.peak_equity - self.total_pnl
        if dd > self.max_drawdown:
            self.max_drawdown = dd

        # 更新衍生指标
        self.win_rate = self.wins / self.trades if self.trades > 0 else 0.0
        self.profit_factor = (
            self.gross_profit / self.gross_loss
            if self.gross_loss > 0 else float("inf")
        )
        self.r_dd_ratio = (
            self.total_pnl / self.max_drawdown
            if self.max_drawdown > 0 else float("inf")
        )
        self.avg_r = self.total_pnl / self.trades if self.trades > 0 else 0.0
        self.last_updated = time.time()


@dataclass
class ExperimentGroup:
    """一个实验组 (A组或B组)。"""
    group_id: str = ""           # "alpha_v5" 或自定义
    label: str = ""              # 显示名称
    params: dict[str, Any] = field(default_factory=dict)
    metrics: ExperimentMetrics = field(default_factory=ExperimentMetrics)
    is_active: bool = True       # 是否在接收信号
    is_live: bool = False        # True=实盘执行, False=shadow模式


@dataclass
class Experiment:
    """一个AB实验。"""
    experiment_id: str = ""
    name: str = ""
    symbol: str = ""             # 目标币种 (空=全局)
    created_at: float = 0.0
    status: str = "running"      # "running", "completed", "cancelled"
    group_a: ExperimentGroup = field(default_factory=ExperimentGroup)
    group_b: ExperimentGroup = field(default_factory=ExperimentGroup)
    min_trades: int = 50         # 最低交易数才可评估
    auto_switch: bool = False    # 是否自动切换 (默认需要人工确认)
    conclusion: str = ""         # 实验结论
    concluded_at: float = 0.0


class ExperimentManager:
    """
    AB实验管理器。

    - 维护 Group_Alpha_V5 基线组 (当前12币种V5配置)
    - 创建/管理B组实验
    - 实时对比A/B组指标
    - 人工确认后切换参数
    """

    def __init__(self) -> None:
        self._experiments: dict[str, Experiment] = {}
        self._baseline: dict[str, dict[str, Any]] = {}  # symbol -> golden config
        EXPERIMENT_DIR.mkdir(parents=True, exist_ok=True)
        self._load_baseline()
        self._load_experiments()

    def _load_baseline(self) -> None:
        """从config/strategies/加载12币种V5 golden配置作为Group_Alpha_V5。"""
        if not CONFIG_DIR.exists():
            return
        for f in CONFIG_DIR.glob("*02_golden.json"):
            try:
                with open(f) as fp:
                    config = json.load(fp)
                # 从strategy_id提取币种名 (如 "btc02_golden" -> "BTCUSDT")
                sid = config.get("strategy_id", "")
                coin = sid.split("02_")[0].upper()
                symbol = f"{coin}USDT"
                self._baseline[symbol] = config
            except Exception as e:
                logger.warning("Failed to load baseline config %s: %s", f, e)

        logger.info(
            "[ExperimentManager] Loaded Group_Alpha_V5 baseline: %d coins",
            len(self._baseline),
        )

    def _load_experiments(self) -> None:
        """从磁盘加载已有实验。"""
        for f in EXPERIMENT_DIR.glob("*.json"):
            try:
                with open(f) as fp:
                    data = json.load(fp)
                exp = self._deserialize_experiment(data)
                self._experiments[exp.experiment_id] = exp
            except Exception as e:
                logger.warning("Failed to load experiment %s: %s", f, e)

    def _save_experiment(self, exp: Experiment) -> None:
        """保存实验到磁盘。"""
        path = EXPERIMENT_DIR / f"{exp.experiment_id}.json"
        data = self._serialize_experiment(exp)
        with open(path, "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

    @property
    def baseline(self) -> dict[str, dict[str, Any]]:
        """返回Group_Alpha_V5基线配置。"""
        return dict(self._baseline)

    @property
    def experiments(self) -> dict[str, Experiment]:
        return dict(self._experiments)

    def get_baseline_params(self, symbol: str) -> dict[str, Any]:
        """获取指定币种的V5基线参数。"""
        config = self._baseline.get(symbol, {})
        return {
            "signal": config.get("signal", {}),
            "exit_rules": config.get("exit_rules", {}),
            "backtest_metrics": config.get("回测指标_R倍数", {}),
        }

    def create_experiment(
        self,
        name: str,
        symbol: str,
        param_changes: dict[str, Any],
        min_trades: int = 50,
    ) -> Experiment:
        """
        创建一个AB实验。

        Args:
            name: 实验名称 (如 "AAVE止损调窄0.1")
            symbol: 目标币种 (如 "AAVEUSDT")
            param_changes: B组参数修改 (如 {"atr_sl_multiplier": 7.0})
            min_trades: 最低交易数
        """
        exp_id = f"exp_{int(time.time())}_{symbol.lower()}"

        # A组 = 当前V5基线
        baseline_params = self.get_baseline_params(symbol)
        group_a = ExperimentGroup(
            group_id="alpha_v5",
            label="Group_Alpha_V5 (基线)",
            params=baseline_params,
            is_active=True,
            is_live=True,
        )

        # B组 = 基线 + 参数修改
        b_params = json.loads(json.dumps(baseline_params))  # deep copy
        for key, value in param_changes.items():
            # 支持嵌套键: "exit_rules.atr_sl_multiplier"
            parts = key.split(".")
            target = b_params
            for part in parts[:-1]:
                target = target.setdefault(part, {})
            target[parts[-1]] = value

        group_b = ExperimentGroup(
            group_id=f"beta_{exp_id}",
            label=f"Group_B ({name})",
            params=b_params,
            is_active=True,
            is_live=False,  # Shadow模式，不影响实盘
        )

        exp = Experiment(
            experiment_id=exp_id,
            name=name,
            symbol=symbol,
            created_at=time.time(),
            status="running",
            group_a=group_a,
            group_b=group_b,
            min_trades=min_trades,
        )

        self._experiments[exp_id] = exp
        self._save_experiment(exp)

        logger.info(
            "[ExperimentManager] Created experiment '%s' for %s: %s",
            name, symbol, param_changes,
        )
        return exp

    def record_trade(
        self,
        experiment_id: str,
        group: str,
        pnl: float,
    ) -> None:
        """记录一笔交易到指定实验组。"""
        exp = self._experiments.get(experiment_id)
        if not exp or exp.status != "running":
            return

        if group == "a":
            exp.group_a.metrics.record_trade(pnl)
        elif group == "b":
            exp.group_b.metrics.record_trade(pnl)

        self._save_experiment(exp)

    def get_comparison(self, experiment_id: str) -> dict[str, Any] | None:
        """获取实验的A/B对比数据。"""
        exp = self._experiments.get(experiment_id)
        if not exp:
            return None

        a = exp.group_a.metrics
        b = exp.group_b.metrics

        return {
            "experiment_id": exp.experiment_id,
            "name": exp.name,
            "symbol": exp.symbol,
            "status": exp.status,
            "min_trades": exp.min_trades,
            "group_a": {
                "label": exp.group_a.label,
                "trades": a.trades,
                "win_rate": a.win_rate,
                "profit_factor": a.profit_factor,
                "r_dd_ratio": a.r_dd_ratio,
                "total_pnl": a.total_pnl,
                "max_drawdown": a.max_drawdown,
                "avg_r": a.avg_r,
                "is_live": exp.group_a.is_live,
            },
            "group_b": {
                "label": exp.group_b.label,
                "trades": b.trades,
                "win_rate": b.win_rate,
                "profit_factor": b.profit_factor,
                "r_dd_ratio": b.r_dd_ratio,
                "total_pnl": b.total_pnl,
                "max_drawdown": b.max_drawdown,
                "avg_r": b.avg_r,
                "is_live": exp.group_b.is_live,
            },
            "evaluable": a.trades >= exp.min_trades and b.trades >= exp.min_trades,
            "b_wins": (
                b.r_dd_ratio > a.r_dd_ratio
                if a.trades >= exp.min_trades and b.trades >= exp.min_trades
                else None
            ),
        }

    def conclude_experiment(
        self,
        experiment_id: str,
        switch_to_b: bool,
    ) -> str:
        """
        人工确认实验结论。

        Args:
            switch_to_b: True=切换到B组参数, False=保持A组
        """
        exp = self._experiments.get(experiment_id)
        if not exp or exp.status != "running":
            return "实验不存在或已结束"

        if switch_to_b:
            # 将B组参数写入golden配置
            symbol = exp.symbol
            config = self._baseline.get(symbol, {})
            b_params = exp.group_b.params

            # 更新signal和exit_rules
            if "signal" in b_params:
                config["signal"] = b_params["signal"]
            if "exit_rules" in b_params:
                config["exit_rules"] = b_params["exit_rules"]

            # 写回配置文件
            coin = symbol.replace("USDT", "").lower()
            config_path = CONFIG_DIR / f"{coin}02_golden.json"
            with open(config_path, "w") as f:
                json.dump(config, f, indent=2, ensure_ascii=False)

            self._baseline[symbol] = config
            exp.conclusion = f"切换到B组: {exp.group_b.label}"
            logger.info("[ExperimentManager] Switched %s to group B params", symbol)
        else:
            exp.conclusion = "保持A组基线参数"

        exp.status = "completed"
        exp.concluded_at = time.time()
        self._save_experiment(exp)
        return exp.conclusion

    def list_running(self) -> list[dict[str, Any]]:
        """列出所有正在运行的实验。"""
        results = []
        for exp in self._experiments.values():
            if exp.status == "running":
                comp = self.get_comparison(exp.experiment_id)
                if comp:
                    results.append(comp)
        return results

    def get_baseline_ranking(self) -> list[dict[str, Any]]:
        """
        获取Group_Alpha_V5基线的12币种收益回撤比排名。
        从golden配置中读取回测指标。
        """
        ranking = []
        for symbol, config in self._baseline.items():
            metrics = config.get("回测指标_R倍数", {})
            ranking.append({
                "symbol": symbol,
                "display_name": config.get("display_name", symbol),
                "年化收益率": metrics.get("年化收益率", 0),
                "最大回撤": metrics.get("最大回撤", 0),
                "收益回撤比": metrics.get("收益回撤比", 0),
                "胜率": metrics.get("胜率", 0),
                "盈亏比": metrics.get("盈亏比", 0),
                "每年交易数": metrics.get("每年交易数", 0),
                "最大连亏": metrics.get("最大连亏", 0),
                "version": config.get("version", 5),
            })
        # 按收益回撤比降序
        ranking.sort(key=lambda x: x["收益回撤比"], reverse=True)
        return ranking

    @staticmethod
    def _serialize_experiment(exp: Experiment) -> dict[str, Any]:
        return {
            "experiment_id": exp.experiment_id,
            "name": exp.name,
            "symbol": exp.symbol,
            "created_at": exp.created_at,
            "status": exp.status,
            "min_trades": exp.min_trades,
            "auto_switch": exp.auto_switch,
            "conclusion": exp.conclusion,
            "concluded_at": exp.concluded_at,
            "group_a": {
                "group_id": exp.group_a.group_id,
                "label": exp.group_a.label,
                "params": exp.group_a.params,
                "metrics": asdict(exp.group_a.metrics),
                "is_active": exp.group_a.is_active,
                "is_live": exp.group_a.is_live,
            },
            "group_b": {
                "group_id": exp.group_b.group_id,
                "label": exp.group_b.label,
                "params": exp.group_b.params,
                "metrics": asdict(exp.group_b.metrics),
                "is_active": exp.group_b.is_active,
                "is_live": exp.group_b.is_live,
            },
        }

    @staticmethod
    def _deserialize_experiment(data: dict[str, Any]) -> Experiment:
        ga_data = data.get("group_a", {})
        gb_data = data.get("group_b", {})

        group_a = ExperimentGroup(
            group_id=ga_data.get("group_id", ""),
            label=ga_data.get("label", ""),
            params=ga_data.get("params", {}),
            metrics=ExperimentMetrics(**ga_data.get("metrics", {})),
            is_active=ga_data.get("is_active", True),
            is_live=ga_data.get("is_live", True),
        )
        group_b = ExperimentGroup(
            group_id=gb_data.get("group_id", ""),
            label=gb_data.get("label", ""),
            params=gb_data.get("params", {}),
            metrics=ExperimentMetrics(**gb_data.get("metrics", {})),
            is_active=gb_data.get("is_active", True),
            is_live=gb_data.get("is_live", False),
        )

        return Experiment(
            experiment_id=data.get("experiment_id", ""),
            name=data.get("name", ""),
            symbol=data.get("symbol", ""),
            created_at=data.get("created_at", 0),
            status=data.get("status", "running"),
            group_a=group_a,
            group_b=group_b,
            min_trades=data.get("min_trades", 50),
            auto_switch=data.get("auto_switch", False),
            conclusion=data.get("conclusion", ""),
            concluded_at=data.get("concluded_at", 0),
        )
