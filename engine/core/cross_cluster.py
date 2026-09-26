"""Cross-Cluster Learning - Transfer knowledge between CHOP and TREND.

Prevents overfitting to individual clusters by sharing learned
parameters and behavioral patterns between market types.
"""
from __future__ import annotations

import json
import numpy as np
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


class ClusterKnowledge:
    """Knowledge extracted from a single cluster."""

    def __init__(self, cluster: str):
        self.cluster = cluster
        self.dese_k_values: list[float] = []
        self.state1_values: list[float] = []
        self.state2_values: list[float] = []
        self.trailing_values: list[float] = []
        self.win_rates: list[float] = []
        self.pnl_values: list[float] = []
        self.false_kill_rates: list[float] = []

    def add_sample(self, params: dict[str, Any], metrics: dict[str, Any]):
        """Add a sample from a coin in this cluster."""
        self.dese_k_values.append(float(params.get("dese_k", 0.2)))
        self.state1_values.append(float(params.get("state1_threshold", 1.0)))
        self.state2_values.append(float(params.get("state2_threshold", 2.0)))
        self.trailing_values.append(float(params.get("trailing_step", 0.2)))
        self.win_rates.append(float(metrics.get("win_rate", 0)))
        self.pnl_values.append(float(metrics.get("pnl_r", 0)))
        self.false_kill_rates.append(float(metrics.get("false_kill_rate", 0)))

    @property
    def n_samples(self) -> int:
        return len(self.dese_k_values)

    def get_centroid(self) -> dict[str, float]:
        """Get the centroid (mean) of all parameters."""
        if self.n_samples == 0:
            return {}
        return {
            "dese_k": float(np.mean(self.dese_k_values)),
            "state1_threshold": float(np.mean(self.state1_values)),
            "state2_threshold": float(np.mean(self.state2_values)),
            "trailing_step": float(np.mean(self.trailing_values)),
        }

    def get_stability(self) -> float:
        """Get parameter stability (inverse of variance)."""
        if self.n_samples < 2:
            return 1.0
        variances = [
            float(np.var(self.dese_k_values)),
            float(np.var(self.state1_values)),
            float(np.var(self.state2_values)),
            float(np.var(self.trailing_values)),
        ]
        avg_var = np.mean(variances)
        return 1.0 / (1.0 + avg_var * 100)

    def get_performance(self) -> dict[str, float]:
        """Get aggregate performance metrics."""
        if self.n_samples == 0:
            return {}
        return {
            "avg_win_rate": float(np.mean(self.win_rates)),
            "avg_pnl": float(np.mean(self.pnl_values)),
            "avg_false_kill": float(np.mean(self.false_kill_rates)),
            "stability": self.get_stability(),
        }


class CrossClusterLearner:
    """Learns by transferring knowledge between clusters."""

    def __init__(self):
        self.clusters: dict[str, ClusterKnowledge] = {
            "CHOP": ClusterKnowledge("CHOP"),
            "TREND": ClusterKnowledge("TREND"),
            "HYBRID": ClusterKnowledge("HYBRID"),
        }
        self.transfer_weights: dict[str, dict[str, float]] = {
            "CHOP": {"CHOP": 1.0, "TREND": 0.2, "HYBRID": 0.3},
            "TREND": {"CHOP": 0.2, "TREND": 1.0, "HYBRID": 0.3},
            "HYBRID": {"CHOP": 0.3, "TREND": 0.3, "HYBRID": 1.0},
        }

    def add_coin(self, cluster: str, params: dict[str, Any], metrics: dict[str, Any]):
        """Add a coin's data to its cluster."""
        if cluster in self.clusters:
            self.clusters[cluster].add_sample(params, metrics)

    def get_blended_params(self, target_cluster: str) -> dict[str, float]:
        """Get parameters for a cluster, blended with knowledge from other clusters.

        This prevents overfitting to a single cluster by incorporating
        knowledge from related clusters with appropriate weights.
        """
        if target_cluster not in self.clusters:
            return {}

        weights = self.transfer_weights.get(target_cluster, {})
        blended = {"dese_k": 0, "state1_threshold": 0, "state2_threshold": 0, "trailing_step": 0}
        total_weight = 0.0

        for source_cluster, weight in weights.items():
            if source_cluster not in self.clusters:
                continue
            knowledge = self.clusters[source_cluster]
            if knowledge.n_samples == 0:
                continue

            centroid = knowledge.get_centroid()
            stability = knowledge.get_stability()
            effective_weight = weight * stability

            for key in blended:
                blended[key] += centroid.get(key, 0) * effective_weight
            total_weight += effective_weight

        if total_weight > 0:
            for key in blended:
                blended[key] /= total_weight

        return blended

    def get_transfer_report(self) -> dict[str, Any]:
        """Generate a report of cross-cluster knowledge transfer."""
        report = {}
        for cluster_name, knowledge in self.clusters.items():
            report[cluster_name] = {
                "samples": knowledge.n_samples,
                "centroid": knowledge.get_centroid(),
                "performance": knowledge.get_performance(),
                "blended_params": self.get_blended_params(cluster_name),
            }
        return report

    def should_transfer(self, from_cluster: str, to_cluster: str) -> bool:
        """Check if knowledge transfer between clusters is beneficial."""
        if from_cluster not in self.clusters or to_cluster not in self.clusters:
            return False

        from_k = self.clusters[from_cluster]
        to_k = self.clusters[to_cluster]

        if from_k.n_samples < 3 or to_k.n_samples < 3:
            return False

        from_perf = from_k.get_performance()
        to_perf = to_k.get_performance()

        # Transfer if source has better stability or lower false kill rate
        if from_perf.get("stability", 0) > to_perf.get("stability", 0) * 1.2:
            return True
        if from_perf.get("avg_false_kill", 1) < to_perf.get("avg_false_kill", 1) * 0.8:
            return True

        return False

    def save(self, path: Path | None = None):
        """Save cross-cluster knowledge."""
        if path is None:
            path = ROOT / "state_live" / "cross_cluster_knowledge.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.get_transfer_report(), indent=2) + "\n", encoding="utf-8")
