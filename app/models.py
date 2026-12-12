"""Core domain models for Monero RPC snapshots and ETA estimates."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class NetworkInfo:
    height: int
    top_block_hash: str
    difficulty: int
    target_block_time_s: int
    tx_pool_size: int
    block_weight_limit: int
    block_weight_median: int
    synchronized: bool
    nettype: str
    version: str


@dataclass(frozen=True)
class FeeEstimate:
    base_fee_per_byte: int
    fees_per_byte: tuple[int, int, int, int]  # (slow, normal, fast, fastest)
    quantization_mask: int


@dataclass(frozen=True)
class BlockHeader:
    height: int
    hash: str
    timestamp: int
    block_weight: int
    block_size: int
    num_txes: int
    reward: int
    long_term_weight: int


@dataclass(frozen=True)
class PoolTransaction:
    tx_hash: str
    weight: int
    fee: int
    receive_time: int
    double_spend_seen: bool = False
    do_not_relay: bool = False
    kept_by_block: bool = False

    @property
    def fee_per_byte(self) -> float:
        return self.fee / self.weight if self.weight > 0 else 0.0


@dataclass(frozen=True)
class HistoricalContext:
    """Sliding-window EWMA history passed from storage/collector into the ETA engine."""

    ewma_tier_shares: tuple[float, float, float, float] | None = None
    ewma_tier_spill_probs: tuple[float, float, float, float] | None = None
    prev_status_level: str | None = None


@dataclass(frozen=True)
class TierEta:
    tier: str  # slow | normal | fast | fastest
    multiplier: float
    fee_per_byte: int  # atomic units / byte
    typical_fee_xmr: float  # estimated fee for a typical tx in XMR
    est_blocks: int
    mean_min: float
    p50_min: float
    p90_min: float
    capped: bool = False  # True if still waiting past simulation horizon
    spill_prob: float = 0.0  # probability of spilling beyond block 1 (0.0 - 1.0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TierPoolBucket:
    tier: str
    tx_count: int
    weight_kb: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EtaSnapshot:
    ts: int
    height: int
    top_block_hash: str
    nettype: str
    synchronized: bool
    mempool_mode: str  # "full" | "stats_fallback"

    # Mempool metrics
    mempool_txs: int
    mempool_weight_kb: float
    median_tx_weight_kb: float
    longest_wait_s: int
    longest_wait_fee_xmr: float
    longest_wait_weight_kb: float

    # Block metrics
    block_weight_limit_kb: float
    block_weight_median_kb: float  # effective M_100 (>= 300 kB penalty-free baseline)
    raw_m100_kb: float
    med_30_weight_kb: float
    med_10_weight_kb: float
    avg_30_weight_kb: float
    block_usage_pct: float
    predicted_mb_per_day: float
    tph: float
    avg_block_interval_s: float

    # Fees & ETA
    base_fee_per_byte: int
    status_level: str  # "smooth" | "busy" | "congested"
    recommended_tier: str = "normal"  # "slow" | "normal" | "fast" | "fastest"
    recommendation_code: str = "smooth_any"
    tiers: dict[str, TierEta] = field(default_factory=dict)
    pool_buckets: dict[str, TierPoolBucket] = field(default_factory=dict)
    recent_blocks: list[dict[str, Any]] = field(default_factory=list)

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "height": self.height,
            "top_block_hash": self.top_block_hash,
            "nettype": self.nettype,
            "synchronized": self.synchronized,
            "status_level": self.status_level,
            "recommendation": {
                "tier": self.recommended_tier,
                "code": self.recommendation_code,
            },
            "mempool": {
                "txs": self.mempool_txs,
                "weight_kb": round(self.mempool_weight_kb, 2),
                "median_tx_weight_kb": round(self.median_tx_weight_kb, 2),
                "longest_wait_s": self.longest_wait_s,
                "longest_wait_fee_xmr": round(self.longest_wait_fee_xmr, 8),
                "longest_wait_weight_kb": round(self.longest_wait_weight_kb, 2),
                "buckets": {k: v.to_dict() for k, v in self.pool_buckets.items()},
            },
            "blocks": {
                "weight_limit_kb": round(self.block_weight_limit_kb, 2),
                "weight_median_kb": round(self.block_weight_median_kb, 2),
                "raw_m100_kb": round(self.raw_m100_kb, 2),
                "med_30_weight_kb": round(self.med_30_weight_kb, 2),
                "med_10_weight_kb": round(self.med_10_weight_kb, 2),
                "avg_30_weight_kb": round(self.avg_30_weight_kb, 2),
                "usage_pct": round(self.block_usage_pct, 2),
                "predicted_mb_per_day": round(self.predicted_mb_per_day, 2),
                "tph": round(self.tph, 1),
                "avg_interval_s": round(self.avg_block_interval_s, 1),
            },
            "fees": {
                "base_fee_per_byte": self.base_fee_per_byte,
                "tiers": {k: v.to_dict() for k, v in self.tiers.items()},
            },
        }
