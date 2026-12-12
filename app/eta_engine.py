"""Hybrid Monero ETA estimation engine.

Combines forward miner block-template simulation with low-frequency historical
traffic & stochastic Poisson arrival modeling:
1. Penalty-free effective block weight median: M = max(300_000, M_100)
2. Quadratic block reward penalty beyond M:
       Penalty(W) = R * ((W / M) - 1)^2,  for M < W <= 2 * M
3. Forward miner simulation (`fill_block_template`) sorts mempool txs by
   fee-per-byte descending, includes iff marginal fee >= marginal penalty,
   and rolls M_100 across simulated blocks for multi-block backlogs.
4. For 1-block tiers, models stochastic next-block arrival risk under
   T_1 ~ Exp(1/120s) using a 60-block (~2h) EWMA arrival rate and recent EWMA
   fee-tier mix / spillover history, smoothly interpolating between Erlang(1)
   and Erlang(2) without discontinuity.
5. Network status uses a 60-block EWMA load, passive slow-block buildup
   filtering, and hysteresis to prevent false busy/congested flickers.
"""

from __future__ import annotations

import math
import statistics
import time
from collections import deque

from app.models import (
    BlockHeader,
    EtaSnapshot,
    FeeEstimate,
    HistoricalContext,
    NetworkInfo,
    PoolTransaction,
    TierEta,
    TierPoolBucket,
)

# Consensus constants (Monero v0.18+ / Tail emission)
MIN_PENALTY_FREE_WEIGHT = 300_000  # bytes (300 kB)
TAIL_EMISSION_ATOMIC = 600_000_000_000  # 0.6 XMR in piconero
COINBASE_OVERHEAD_BYTES = 1_000  # approximate miner coinbase tx weight
DEFAULT_TYPICAL_TX_WEIGHT = 1_500  # typical 1-in-2-out BP+ tx (~1.4-1.6 kB)
MAX_SIM_BLOCKS = 60  # simulation horizon (2 hours nominal)
TARGET_BLOCK_TIME_S = 120.0
ATOMIC_PER_XMR = 1e12

# Hybrid low-frequency EWMA parameters
EWMA_BLOCK_WINDOW = 60  # ~2 hours of on-chain blocks
EWMA_HALF_LIFE_BLOCKS = 20.0  # ~40 minutes half-life
DEFAULT_TIER_SHARES = (0.65, 0.22, 0.12, 0.01)  # Monero mainnet empirical prior
TIER_PRIOR_WEIGHT_BYTES = 150_000.0  # smooth blending strength when history is empty
SAME_TIER_RACE_FACTOR = 0.25  # FIFO-aware: only ~25% of newly arriving same-tier txs race ahead
HIST_SPILL_BLEND_WEIGHT = 0.30  # weight of recent EWMA empirical spillover
MAX_PASSIVE_BUILDUP_WINDOW_S = 600.0  # cap passive buildup credit at 10 min

TIER_NAMES = ("slow", "normal", "fast", "fastest")


def block_penalty(weight: float, effective_median: float, base_reward: float) -> float:
    """Monero quadratic block reward penalty in atomic units."""
    if weight <= effective_median or effective_median <= 0:
        return 0.0
    ratio = (weight / effective_median) - 1.0
    if ratio >= 1.0:
        return base_reward
    return base_reward * (ratio * ratio)


def erlang_cdf(t_seconds: float, k_blocks: int, mean_block_s: float = TARGET_BLOCK_TIME_S) -> float:
    """CDF of waiting time for k Poisson block arrivals (Erlang distribution)."""
    if k_blocks <= 0 or t_seconds <= 0:
        return 0.0
    mu = max(1.0, float(mean_block_s))
    lam_t = t_seconds / mu
    # Compute sum_{j=0}^{k-1} (lam_t^j / j!) * exp(-lam_t) stably in log-space for large k
    total = 0.0
    for j in range(k_blocks):
        log_term = j * math.log(lam_t) - math.lgamma(j + 1) - lam_t
        total += math.exp(log_term)
    return max(0.0, min(1.0, 1.0 - total))


def erlang_quantile_minutes(
    prob: float,
    k_blocks: int,
    mean_block_s: float = TARGET_BLOCK_TIME_S,
) -> float:
    """Invert Erlang CDF via bisection to find wait time in minutes at confidence `prob`."""
    if k_blocks <= 0:
        return 0.0
    p = max(1e-6, min(1.0 - 1e-6, float(prob)))
    mu = max(1.0, float(mean_block_s))
    lo = 0.0
    # Upper bound comfortably above quantile
    hi = max(mu * (k_blocks + 8 * math.sqrt(k_blocks) + 12), 600.0)
    for _ in range(32):
        if erlang_cdf(hi, k_blocks, mu) >= p:
            break
        hi *= 2.0
    for _ in range(50):
        mid = (lo + hi) * 0.5
        if erlang_cdf(mid, k_blocks, mu) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) * 0.5 / 60.0


def economic_block_capacity(
    fee_per_byte: float,
    effective_median: float,
    base_reward: float,
) -> float:
    """Max block weight (bytes) where marginal penalty <= fee_per_byte (capped at 2*M)."""
    if effective_median <= 0:
        return float(MIN_PENALTY_FREE_WEIGHT)
    if base_reward <= 0 or fee_per_byte <= 0:
        return float(effective_median)
    # d/dW [R * (W/M - 1)^2] = (2*R/M) * (W/M - 1) <= fee_per_byte
    expansion = (fee_per_byte * effective_median) / (2.0 * base_reward)
    return float(effective_median) * min(2.0, 1.0 + max(0.0, expansion))


def stochastic_next_block_cdf(
    t_seconds: float,
    t_star_seconds: float,
    mean_block_s: float = TARGET_BLOCK_TIME_S,
) -> float:
    """Exact CDF of wait time W = T_1 (if T_1 <= t*) else T_1 + T_2 for T_i ~ Exp(1/mu).

    Smoothly interpolates between Erlang(k=1) as t* -> inf and Erlang(k=2) as t* -> 0.
    """
    if t_seconds <= 0:
        return 0.0
    mu = max(1.0, float(mean_block_s))
    if t_star_seconds <= 0:
        return max(0.0, min(1.0, 1.0 - math.exp(-t_seconds / mu) * (1.0 + t_seconds / mu)))
    if t_seconds <= t_star_seconds:
        return max(0.0, min(1.0, 1.0 - math.exp(-t_seconds / mu)))
    return max(
        0.0,
        min(1.0, 1.0 - math.exp(-t_seconds / mu) * (1.0 + (t_seconds - t_star_seconds) / mu)),
    )


def stochastic_next_block_quantile_minutes(
    prob: float,
    t_star_seconds: float,
    mean_block_s: float = TARGET_BLOCK_TIME_S,
) -> float:
    """Invert `stochastic_next_block_cdf` via bisection to find wait time in minutes."""
    p = max(1e-6, min(1.0 - 1e-6, float(prob)))
    mu = max(1.0, float(mean_block_s))
    lo = 0.0
    hi = max(mu * 16.0, 1200.0)
    for _ in range(32):
        if stochastic_next_block_cdf(hi, t_star_seconds, mu) >= p:
            break
        hi *= 2.0
    for _ in range(50):
        mid = (lo + hi) * 0.5
        if stochastic_next_block_cdf(mid, t_star_seconds, mu) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) * 0.5 / 60.0


def ewma_block_weight(
    headers: list[BlockHeader],
    window: int = EWMA_BLOCK_WINDOW,
    half_life_blocks: float = EWMA_HALF_LIFE_BLOCKS,
) -> float:
    """Exponentially weighted moving average of recent block weights (bytes)."""
    recent = headers[-window:]
    if not recent:
        return 0.0
    decay = math.log(2.0) / max(1.0, half_life_blocks)
    n = len(recent)
    num = 0.0
    den = 0.0
    for idx, hdr in enumerate(recent):
        age = (n - 1) - idx
        w = math.exp(-decay * age)
        num += w * float(hdr.block_weight)
        den += w
    return num / den if den > 0 else 0.0


def estimate_arrival_rate_bps(
    headers: list[BlockHeader],
    target_block_time_s: float = TARGET_BLOCK_TIME_S,
    window: int = EWMA_BLOCK_WINDOW,
    half_life_blocks: float = EWMA_HALF_LIFE_BLOCKS,
) -> float:
    """Renewal-reward EWMA tx-weight arrival rate (bytes/sec) over recent blocks.

    Weighting both tx bytes and inter-block durations by the same decay cancels
    out Poisson block-interval variance while capturing low-frequency demand waves.
    """
    recent = headers[-window:]
    if not recent:
        return 0.0
    if len(recent) == 1:
        tx_w = max(0.0, float(recent[0].block_weight) - COINBASE_OVERHEAD_BYTES)
        return tx_w / max(1.0, float(target_block_time_s))

    decay = math.log(2.0) / max(1.0, half_life_blocks)
    n = len(recent)
    num_bytes = 0.0
    den_secs = 0.0
    for idx in range(1, n):
        age = (n - 1) - idx
        w = math.exp(-decay * age)
        tx_w = max(0.0, float(recent[idx].block_weight) - COINBASE_OVERHEAD_BYTES)
        dt = float(recent[idx].timestamp - recent[idx - 1].timestamp)
        dt = min(1200.0, max(10.0, dt)) if dt > 0 else float(target_block_time_s)
        num_bytes += w * tx_w
        den_secs += w * dt
    return num_bytes / den_secs if den_secs > 0 else 0.0


def _resolve_tier_shares(
    bucket_bytes: dict[str, int],
    context: HistoricalContext | None,
) -> tuple[float, float, float, float]:
    """Resolve normalized (slow, normal, fast, fastest) traffic shares."""
    if context is not None and context.ewma_tier_shares is not None:
        raw = [max(0.0, float(v)) for v in context.ewma_tier_shares]
        total = sum(raw)
        if total > 0:
            return (raw[0] / total, raw[1] / total, raw[2] / total, raw[3] / total)

    obs = [max(0.0, float(bucket_bytes.get(name, 0))) for name in TIER_NAMES]
    obs_total = sum(obs)
    blended = [
        obs[i] + DEFAULT_TIER_SHARES[i] * TIER_PRIOR_WEIGHT_BYTES
        for i in range(4)
    ]
    total = sum(blended)
    if obs_total <= 0 or total <= 0:
        return DEFAULT_TIER_SHARES
    return (blended[0] / total, blended[1] / total, blended[2] / total, blended[3] / total)


def classify_fee_tier(fee_per_byte: float, fees_per_byte: tuple[int, int, int, int]) -> str:
    """Assign a transaction to its nearest Monero priority tier."""
    slow_f, normal_f, fast_f, fastest_f = fees_per_byte
    # Geometric midpoints cleanly separate discrete multipliers (1x / 5x / 25x / 1000x)
    t_normal = math.sqrt(slow_f * normal_f) if normal_f > slow_f else normal_f * 0.9
    t_fast = math.sqrt(normal_f * fast_f) if fast_f > normal_f else fast_f * 0.9
    t_fastest = math.sqrt(fast_f * fastest_f) if fastest_f > fast_f else fastest_f * 0.9

    if fee_per_byte >= t_fastest:
        return "fastest"
    if fee_per_byte >= t_fast:
        return "fast"
    if fee_per_byte >= t_normal:
        return "normal"
    return "slow"


def _infer_base_reward(info: NetworkInfo, headers: list[BlockHeader]) -> float:
    """Infer base block reward (excluding tx fees) in atomic units."""
    # Mainnet has been in constant 0.6 XMR tail emission since block 2,641,623 (May 2022)
    if info.nettype == "mainnet" and info.height >= 2_641_623:
        return float(TAIL_EMISSION_ATOMIC)
    rewards = [h.reward for h in headers[-20:] if h.reward > 0]
    if rewards:
        # Minimum observed reward in recent window closely approximates base reward without fees
        return float(max(TAIL_EMISSION_ATOMIC, min(rewards)))
    return float(TAIL_EMISSION_ATOMIC)


def simulate_tier_eta_blocks(
    mempool_txs: list[PoolTransaction],
    recent_block_weights: list[int],
    probe_fee_per_byte: int,
    probe_weight: int,
    base_reward: float,
    max_blocks: int = MAX_SIM_BLOCKS,
    incoming_weight_per_block: float = 0.0,
    incoming_fee_per_byte: float = 0.0,
) -> tuple[int, bool]:
    """Simulate Monero miner `fill_block_template` block-by-block for a probe tx.

    Returns (estimated_blocks, capped).
    """
    probe_fee = int(math.ceil(probe_fee_per_byte * probe_weight))

    # Build initial queue of tuples: (fee_per_byte, is_existing, fee, weight, is_probe)
    # Existing txs with equal fee_per_byte sort ahead of our freshly broadcast probe (conservative FIFO)
    queue: list[tuple[float, int, int, int, bool]] = [
        (tx.fee_per_byte, 1, tx.fee, tx.weight, False)
        for tx in mempool_txs
        if tx.weight > 0 and not tx.double_spend_seen
    ]
    queue.append((probe_fee / probe_weight, 0, probe_fee, probe_weight, True))
    queue.sort(key=lambda item: (item[0], item[1]), reverse=True)
    min_tx_w = min(item[3] for item in queue)

    # Rolling 100-block weight window for dynamic M_100 expansion
    if recent_block_weights:
        window = deque(recent_block_weights[-100:], maxlen=100)
        while len(window) < 100:
            window.appendleft(recent_block_weights[0])
    else:
        window = deque([MIN_PENALTY_FREE_WEIGHT] * 100, maxlen=100)

    for block_idx in range(1, max_blocks + 1):
        # For blocks >= 2, optionally model steady background arrivals if higher-paying demand exists
        added_new = False
        if block_idx >= 2 and incoming_weight_per_block >= DEFAULT_TYPICAL_TX_WEIGHT and incoming_fee_per_byte > 0:
            n_new = min(50, int(incoming_weight_per_block // DEFAULT_TYPICAL_TX_WEIGHT))
            if n_new > 0:
                tx_w = int(incoming_weight_per_block / n_new)
                tx_f = int(math.ceil(incoming_fee_per_byte * tx_w))
                if tx_w < min_tx_w:
                    min_tx_w = tx_w
                for _ in range(n_new):
                    queue.append((tx_f / tx_w, 1, tx_f, tx_w, False))
                added_new = True

        if added_new:
            queue.sort(key=lambda item: (item[0], item[1]), reverse=True)

        m100 = statistics.median(window)
        m_eff = max(float(MIN_PENALTY_FREE_WEIGHT), float(m100))
        w_max = 2.0 * m_eff

        current_w = float(COINBASE_OVERHEAD_BYTES)
        remaining: list[tuple[float, int, int, int, bool]] = []
        probe_included = False

        for q_idx, item in enumerate(queue):
            item_fee_rate, _, tx_fee, tx_w, is_probe = item

            # Exact early-exit pruning: since queue is sorted by fee_per_byte descending and
            # delta_penalty(w) / w is strictly increasing for all w >= min_tx_w once
            # current_w + min_tx_w > m_eff, no subsequent tx can fit profitably in this block.
            if current_w + min_tx_w > w_max:
                remaining.extend(queue[q_idx:])
                break
            if current_w + min_tx_w > m_eff:
                min_delta = block_penalty(current_w + min_tx_w, m_eff, base_reward) - block_penalty(
                    current_w, m_eff, base_reward
                )
                if item_fee_rate < (min_delta / min_tx_w) * (1.0 - 1e-12):
                    remaining.extend(queue[q_idx:])
                    break

            next_w = current_w + tx_w
            if next_w > w_max:
                remaining.append(item)
                continue

            if next_w <= m_eff:
                # Inside penalty-free zone: strictly profitable to include
                current_w = next_w
                if is_probe:
                    probe_included = True
            else:
                delta_penalty = block_penalty(next_w, m_eff, base_reward) - block_penalty(
                    current_w, m_eff, base_reward
                )
                if tx_fee >= delta_penalty:
                    current_w = next_w
                    if is_probe:
                        probe_included = True
                else:
                    remaining.append(item)

        if probe_included:
            return block_idx, False

        # Roll the simulated block weight into the M_100 window
        window.append(int(current_w))
        queue = remaining

    return max_blocks, True


def compute_snapshot(
    info: NetworkInfo,
    fee_est: FeeEstimate,
    headers: list[BlockHeader],
    pool_txs: list[PoolTransaction],
    mempool_mode: str = "full",
    now_ts: int | None = None,
    context: HistoricalContext | None = None,
) -> EtaSnapshot:
    """Compute a complete, self-consistent Monero network & ETA snapshot."""
    ts = int(now_ts if now_ts is not None else time.time())

    # Filter valid mineable pool transactions (no obsolete ring_size filter -> FCMP++ ready)
    valid_txs = [tx for tx in pool_txs if tx.weight > 0 and not tx.double_spend_seen]
    tx_weights = [tx.weight for tx in valid_txs]
    mempool_weight_bytes = sum(tx_weights)
    mempool_weight_kb = mempool_weight_bytes / 1024.0
    reported_mempool_txs = (
        max(len(valid_txs), info.tx_pool_size) if mempool_mode == "stats_fallback" else len(valid_txs)
    )
    if mempool_mode == "stats_fallback":
        # Synthesized fallback buckets cap entry count at MAX_SYNTHETIC_TXS, inflating per-entry weight;
        # derive typical tx weight from actual pool count so probe_weight & fee estimates stay realistic.
        if reported_mempool_txs > 0 and mempool_weight_bytes > 0:
            median_tx_weight_bytes = max(1, int(mempool_weight_bytes // reported_mempool_txs))
        else:
            median_tx_weight_bytes = DEFAULT_TYPICAL_TX_WEIGHT
    else:
        median_tx_weight_bytes = int(statistics.median(tx_weights)) if tx_weights else DEFAULT_TYPICAL_TX_WEIGHT
    probe_weight = max(1_000, min(median_tx_weight_bytes, 10_000))

    # Longest waiting transaction in mempool (properly computed via max age, not list[-1])
    longest_wait_s = 0
    longest_wait_fee_xmr = 0.0
    longest_wait_weight_kb = 0.0
    if valid_txs:
        oldest_tx = min(
            (tx for tx in valid_txs if tx.receive_time > 0),
            key=lambda tx: tx.receive_time,
            default=None,
        )
        if oldest_tx is not None:
            longest_wait_s = max(0, ts - oldest_tx.receive_time)
            longest_wait_fee_xmr = oldest_tx.fee / ATOMIC_PER_XMR
            longest_wait_weight_kb = oldest_tx.weight / 1024.0

    # Block statistics from last 100 / 30 / 10 headers
    block_weights_100 = [h.block_weight for h in headers[-100:]]
    last_30 = headers[-30:]
    last_10 = headers[-10:]  # Fixes legacy off-by-one [:9] bug

    raw_m100_bytes = statistics.median(block_weights_100) if block_weights_100 else float(info.block_weight_median)
    eff_m100_bytes = max(float(MIN_PENALTY_FREE_WEIGHT), float(raw_m100_bytes))
    block_limit_bytes = max(float(info.block_weight_limit), 2.0 * eff_m100_bytes)

    med_30_bytes = statistics.median([h.block_weight for h in last_30]) if last_30 else 0.0
    avg_30_bytes = statistics.mean([h.block_weight for h in last_30]) if last_30 else 0.0
    med_10_bytes = statistics.median([h.block_weight for h in last_10]) if last_10 else 0.0
    ewma_60_bytes = ewma_block_weight(headers) if headers else 0.0

    # Smoothed low-frequency block load (60-block EWMA, half-life ~20 blocks / 40 min)
    block_usage_pct = (ewma_60_bytes / eff_m100_bytes) * 100.0 if eff_m100_bytes > 0 else 0.0
    predicted_mb_per_day = (avg_30_bytes * 720.0) / (1024.0 * 1024.0)

    # Actual block interval & true TPH over last 30 blocks
    total_txs_30 = sum(h.num_txes for h in last_30)
    if len(last_30) >= 2:
        elapsed_s = max(1, last_30[-1].timestamp - last_30[0].timestamp)
        avg_block_interval_s = elapsed_s / (len(last_30) - 1)
        tph = total_txs_30 * (3600.0 / elapsed_s)
    else:
        avg_block_interval_s = float(info.target_block_time_s or TARGET_BLOCK_TIME_S)
        tph = float(total_txs_30)

    # Mempool fee-tier histogram buckets
    bucket_counts = {name: 0 for name in TIER_NAMES}
    bucket_bytes = {name: 0 for name in TIER_NAMES}
    for tx in valid_txs:
        tier = classify_fee_tier(tx.fee_per_byte, fee_est.fees_per_byte)
        bucket_counts[tier] += 1
        bucket_bytes[tier] += tx.weight

    if mempool_mode == "stats_fallback" and len(valid_txs) > 0 and reported_mempool_txs > len(valid_txs):
        scale = reported_mempool_txs / len(valid_txs)
        for name in TIER_NAMES:
            if bucket_counts[name] > 0:
                bucket_counts[name] = int(round(bucket_counts[name] * scale))

    pool_buckets = {
        name: TierPoolBucket(
            tier=name,
            tx_count=bucket_counts[name],
            weight_kb=round(bucket_bytes[name] / 1024.0, 2),
        )
        for name in TIER_NAMES
    }

    # Estimate steady background demand & low-frequency arrival rate
    base_reward = _infer_base_reward(info, headers)
    target_s = max(10.0, float(info.target_block_time_s or TARGET_BLOCK_TIME_S))
    arrival_rate_bps = estimate_arrival_rate_bps(headers, target_block_time_s=target_s)
    tier_shares = _resolve_tier_shares(bucket_bytes, context)
    hist_spills = context.ewma_tier_spill_probs if context is not None else None

    incoming_w = min(avg_30_bytes * 0.5, eff_m100_bytes * 0.6) if mempool_weight_bytes > eff_m100_bytes else 0.0
    incoming_fee_rate = float(fee_est.fees_per_byte[1])  # Normal tier

    # Run hybrid block-by-block simulation + stochastic next-block spillover model
    base_f = max(1, fee_est.base_fee_per_byte)
    raw_tiers: list[TierEta] = []
    for idx, name in enumerate(TIER_NAMES):
        f_per_byte = fee_est.fees_per_byte[idx]
        est_blocks, capped = simulate_tier_eta_blocks(
            mempool_txs=valid_txs,
            recent_block_weights=block_weights_100,
            probe_fee_per_byte=f_per_byte,
            probe_weight=probe_weight,
            base_reward=base_reward,
            incoming_weight_per_block=incoming_w,
            incoming_fee_per_byte=incoming_fee_rate,
        )
        raw_fee = f_per_byte * probe_weight
        q = max(1, fee_est.quantization_mask)
        quantized_fee = ((raw_fee + q - 1) // q) * q

        if est_blocks == 1 and not capped:
            # Weight currently in mempool at >= this tier's fee rate
            ahead_bytes = sum(tx.weight for tx in valid_txs if tx.fee_per_byte >= f_per_byte)
            econ_cap = economic_block_capacity(f_per_byte, eff_m100_bytes, base_reward)
            headroom = econ_cap - COINBASE_OVERHEAD_BYTES - ahead_bytes - probe_weight

            # FIFO-aware competing arrival rate: strictly higher tiers jump ahead,
            # while only a small fraction of newly arriving same-tier txs race ahead.
            competing_share = sum(tier_shares[idx + 1 :]) + SAME_TIER_RACE_FACTOR * tier_shares[idx]
            lam_ge = arrival_rate_bps * competing_share

            if headroom <= 0:
                p_spill_model = 1.0
            elif lam_ge > 0:
                t_star_model = headroom / lam_ge
                p_spill_model = math.exp(-t_star_model / target_s)
            else:
                p_spill_model = 0.0

            # Blend forward stochastic risk with recent EWMA empirical spillover
            p_spill = p_spill_model
            if hist_spills is not None:
                hist_p = max(0.0, min(1.0, float(hist_spills[idx])))
                blended_p = (1.0 - HIST_SPILL_BLEND_WEIGHT) * p_spill_model + HIST_SPILL_BLEND_WEIGHT * hist_p
                p_spill = max(p_spill_model, blended_p)
            p_spill = max(0.0, min(1.0, p_spill))

            if p_spill >= 0.9999:
                t_star_eff = 0.0
            elif p_spill <= 1e-9:
                t_star_eff = 1e9
            else:
                t_star_eff = -target_s * math.log(p_spill)

            mean_min = round((target_s * (1.0 + p_spill)) / 60.0, 1)
            p50_min = round(stochastic_next_block_quantile_minutes(0.50, t_star_eff, target_s), 1)
            p90_min = round(stochastic_next_block_quantile_minutes(0.90, t_star_eff, target_s), 1)
        else:
            p_spill = 1.0
            mean_min = round((est_blocks * target_s) / 60.0, 1)
            p50_min = round(erlang_quantile_minutes(0.50, est_blocks, target_s), 1)
            p90_min = round(erlang_quantile_minutes(0.90, est_blocks, target_s), 1)

        raw_tiers.append(
            TierEta(
                tier=name,
                multiplier=round(f_per_byte / base_f, 2),
                fee_per_byte=f_per_byte,
                typical_fee_xmr=round(quantized_fee / ATOMIC_PER_XMR, 8),
                est_blocks=est_blocks,
                mean_min=mean_min,
                p50_min=p50_min,
                p90_min=p90_min,
                capped=capped,
                spill_prob=round(p_spill, 3),
            )
        )

    # Enforce monotonic ordering: slow >= normal >= fast >= fastest
    for idx in range(len(raw_tiers) - 2, -1, -1):
        slower = raw_tiers[idx]
        faster = raw_tiers[idx + 1]
        if (
            slower.est_blocks < faster.est_blocks
            or slower.mean_min < faster.mean_min
            or slower.p50_min < faster.p50_min
            or slower.p90_min < faster.p90_min
            or slower.spill_prob < faster.spill_prob
        ):
            raw_tiers[idx] = TierEta(
                tier=slower.tier,
                multiplier=slower.multiplier,
                fee_per_byte=slower.fee_per_byte,
                typical_fee_xmr=slower.typical_fee_xmr,
                est_blocks=max(slower.est_blocks, faster.est_blocks),
                mean_min=max(slower.mean_min, faster.mean_min),
                p50_min=max(slower.p50_min, faster.p50_min),
                p90_min=max(slower.p90_min, faster.p90_min),
                capped=slower.capped or faster.capped,
                spill_prob=max(slower.spill_prob, faster.spill_prob),
            )

    tiers: dict[str, TierEta] = {t.tier: t for t in raw_tiers}

    # Determine human-friendly traffic status with passive-buildup filtering & hysteresis
    slow_blocks = tiers["slow"].est_blocks
    normal_blocks = tiers["normal"].est_blocks
    fast_blocks = tiers["fast"].est_blocks
    normal_spill = tiers["normal"].spill_prob

    since_last_block_s = max(0, ts - headers[-1].timestamp) if headers else 0
    passive_window_s = min(MAX_PASSIVE_BUILDUP_WINDOW_S, max(target_s, float(since_last_block_s)))
    passive_bytes = min(1.4 * eff_m100_bytes, arrival_rate_bps * passive_window_s)
    excess_mempool_bytes = max(0.0, float(mempool_weight_bytes) - passive_bytes)

    priority_mempool_bytes = bucket_bytes["normal"] + bucket_bytes["fast"] + bucket_bytes["fastest"]
    priority_share = tier_shares[1] + tier_shares[2] + tier_shares[3]
    passive_priority_bytes = min(1.4 * eff_m100_bytes, arrival_rate_bps * priority_share * passive_window_s)
    excess_priority_bytes = max(0.0, float(priority_mempool_bytes) - passive_priority_bytes)

    prev_status = context.prev_status_level if context is not None else None
    if normal_blocks >= 3 or block_usage_pct >= 105.0 or excess_priority_bytes >= 1.8 * eff_m100_bytes:
        status_level = "congested"
    elif prev_status == "congested" and (
        normal_blocks >= 2 or block_usage_pct >= 95.0 or excess_priority_bytes >= 1.3 * eff_m100_bytes
    ):
        status_level = "congested"
    elif (
        normal_blocks >= 2
        or block_usage_pct >= 80.0
        or excess_priority_bytes >= 0.8 * eff_m100_bytes
        or excess_mempool_bytes >= 3.0 * eff_m100_bytes
    ):
        status_level = "busy"
    elif prev_status == "busy" and (
        block_usage_pct >= 72.0
        or excess_priority_bytes >= 0.55 * eff_m100_bytes
        or excess_mempool_bytes >= 2.2 * eff_m100_bytes
    ):
        status_level = "busy"
    else:
        status_level = "smooth"

    if status_level == "congested":
        if normal_blocks == 1 and normal_spill < 0.20:
            recommended_tier = "normal"
            recommendation_code = "busy_normal_1blk"
        elif fast_blocks <= 2:
            recommended_tier = "fast"
            recommendation_code = "congested_fast"
        else:
            recommended_tier = "fastest"
            recommendation_code = "congested_fastest"
    elif status_level == "busy":
        if normal_blocks == 1:
            recommended_tier = "normal"
            recommendation_code = "busy_normal_1blk"
        elif normal_blocks <= 2 and fast_blocks < normal_blocks:
            recommended_tier = "normal"
            recommendation_code = "busy_normal_or_fast"
        else:
            recommended_tier = "fast"
            recommendation_code = "congested_fast"
    else:
        if slow_blocks >= 2:
            recommended_tier = "normal"
            recommendation_code = "slow_queued"
        else:
            recommended_tier = "normal"
            recommendation_code = "smooth_any"

    recent_blocks = [
        {
            "height": h.height,
            "timestamp": h.timestamp,
            "weight_kb": round(h.block_weight / 1024.0, 2),
            "num_txes": h.num_txes,
            "reward_xmr": round(h.reward / ATOMIC_PER_XMR, 6),
        }
        for h in reversed(last_30)
    ]

    return EtaSnapshot(
        ts=ts,
        height=info.height,
        top_block_hash=info.top_block_hash,
        nettype=info.nettype,
        synchronized=info.synchronized,
        mempool_mode=mempool_mode,
        mempool_txs=reported_mempool_txs,
        mempool_weight_kb=mempool_weight_kb,
        median_tx_weight_kb=(median_tx_weight_bytes / 1024.0) if valid_txs else 0.0,
        longest_wait_s=longest_wait_s,
        longest_wait_fee_xmr=longest_wait_fee_xmr,
        longest_wait_weight_kb=longest_wait_weight_kb,
        block_weight_limit_kb=block_limit_bytes / 1024.0,
        block_weight_median_kb=eff_m100_bytes / 1024.0,
        raw_m100_kb=raw_m100_bytes / 1024.0,
        med_30_weight_kb=med_30_bytes / 1024.0,
        med_10_weight_kb=med_10_bytes / 1024.0,
        avg_30_weight_kb=avg_30_bytes / 1024.0,
        block_usage_pct=block_usage_pct,
        predicted_mb_per_day=predicted_mb_per_day,
        tph=tph,
        avg_block_interval_s=avg_block_interval_s,
        base_fee_per_byte=fee_est.base_fee_per_byte,
        status_level=status_level,
        recommended_tier=recommended_tier,
        recommendation_code=recommendation_code,
        tiers=tiers,
        pool_buckets=pool_buckets,
        recent_blocks=recent_blocks,
    )
