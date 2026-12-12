"""Unit tests for the modern Monero ETA engine."""

from __future__ import annotations

import math

from app.eta_engine import (
    MIN_PENALTY_FREE_WEIGHT,
    TAIL_EMISSION_ATOMIC,
    block_penalty,
    classify_fee_tier,
    compute_snapshot,
    erlang_quantile_minutes,
    simulate_tier_eta_blocks,
    stochastic_next_block_quantile_minutes,
)
from app.models import BlockHeader, FeeEstimate, HistoricalContext, NetworkInfo, PoolTransaction


def _make_info(height: int = 3_500_000, tx_pool_size: int = 0) -> NetworkInfo:
    return NetworkInfo(
        height=height,
        top_block_hash="a" * 64,
        difficulty=350_000_000_000,
        target_block_time_s=120,
        tx_pool_size=tx_pool_size,
        block_weight_limit=600_000,
        block_weight_median=300_000,
        synchronized=True,
        nettype="mainnet",
        version="0.18.5.5",
    )


def _make_headers(count: int = 100, weight: int = 120_000, num_txes: int = 40, interval_s: int = 120) -> list[BlockHeader]:
    base_ts = 1_750_000_000
    return [
        BlockHeader(
            height=3_499_900 + i,
            hash=f"{i:064x}",
            timestamp=base_ts + i * interval_s,
            block_weight=weight,
            block_size=weight,
            num_txes=num_txes,
            reward=TAIL_EMISSION_ATOMIC + 1_000_000_000,
            long_term_weight=weight,
        )
        for i in range(count)
    ]


def test_block_penalty_formula() -> None:
    m = 300_000.0
    r = float(TAIL_EMISSION_ATOMIC)
    assert block_penalty(200_000, m, r) == 0.0
    assert block_penalty(300_000, m, r) == 0.0
    # 50% above median -> 0.5^2 = 25% of base reward
    assert math.isclose(block_penalty(450_000, m, r), 0.25 * r, rel_tol=1e-9)
    # 2 * median -> 100% penalty
    assert math.isclose(block_penalty(600_000, m, r), r, rel_tol=1e-9)


def test_erlang_quantiles_for_single_block() -> None:
    # For k=1, Erlang(1, 1/120s) is Exponential(mean=2 min):
    # P50 = 2 * ln(2) ≈ 1.386 min, P90 = 2 * ln(10) ≈ 4.605 min
    p50 = erlang_quantile_minutes(0.50, 1, 120.0)
    p90 = erlang_quantile_minutes(0.90, 1, 120.0)
    assert abs(p50 - 2.0 * math.log(2)) < 0.02
    assert abs(p90 - 2.0 * math.log(10)) < 0.02
    assert erlang_quantile_minutes(0.50, 5, 120.0) > p50


def test_quiet_network_all_tiers_confirm_next_block() -> None:
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 100, 500, 20_000), quantization_mask=10_000)
    headers = _make_headers(100, weight=80_000, num_txes=30)
    pool = [
        PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=150_000, receive_time=1_750_011_900)
        for i in range(10)
    ]
    snap = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=1_750_012_000,
    )
    assert snap.status_level == "smooth"
    assert snap.recommended_tier == "normal"
    assert snap.recommendation_code == "smooth_any"
    assert snap.tiers["slow"].est_blocks == 1
    assert snap.tiers["normal"].est_blocks == 1
    assert snap.tiers["fast"].est_blocks == 1
    assert snap.tiers["fastest"].est_blocks == 1
    assert snap.longest_wait_s == 100
    # 30 blocks * 30 txs / (29 * 120s / 3600s) ≈ 931 TPH
    assert 850 < snap.tph < 1000


def test_spam_backlog_separates_slow_from_normal_and_fast() -> None:
    """When mempool is flooded with 1x spam (> 300kB), Normal/Fast jump the queue while Slow waits."""
    base_fee = 20
    fees = (20, 100, 500, 20_000)
    fee_est = FeeEstimate(base_fee_per_byte=base_fee, fees_per_byte=fees, quantization_mask=10_000)
    headers = _make_headers(100, weight=150_000, num_txes=50)

    # 600 low-fee (1x) spam txs * 1500 B = 900 kB (3x penalty-free block limit)
    spam_pool = [
        PoolTransaction(tx_hash=f"spam{i}", weight=1500, fee=1500 * base_fee, receive_time=1_750_011_000)
        for i in range(600)
    ]
    # Plus 30 normal-fee (5x) txs = 45 kB
    normal_pool = [
        PoolTransaction(tx_hash=f"norm{i}", weight=1500, fee=1500 * fees[1], receive_time=1_750_011_900)
        for i in range(30)
    ]
    pool = spam_pool + normal_pool

    snap = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=1_750_012_000,
    )

    # Normal and Fast jump ahead of 1x spam and confirm in block 1!
    assert snap.tiers["normal"].est_blocks == 1
    assert snap.tiers["fast"].est_blocks == 1
    assert snap.tiers["fastest"].est_blocks == 1
    # Slow sits behind 900 kB of spam -> takes >= 4 blocks
    assert snap.tiers["slow"].est_blocks >= 4
    # Slow-only spam should never trigger congested or recommend Fast when Normal confirms in 1 block
    assert snap.status_level in ("smooth", "busy")
    assert snap.recommended_tier == "normal"
    assert snap.recommendation_code in ("slow_queued", "busy_normal_1blk")
    assert snap.pool_buckets["slow"].tx_count == 600
    assert snap.pool_buckets["normal"].tx_count == 30


def test_high_fee_expands_block_beyond_median() -> None:
    """Fastest (1000x) transactions economically pay the quadratic penalty to expand beyond M100."""
    # Even if 350 kB of 25x txs fill M=300 kB, a 1000x tx pays ~30,000,000 atomic units
    # which easily exceeds marginal penalty near 300 kB.
    pool = [
        PoolTransaction(tx_hash=f"f{i}", weight=2000, fee=2000 * 500, receive_time=100)
        for i in range(175)  # 350 kB
    ]
    blocks, capped = simulate_tier_eta_blocks(
        mempool_txs=pool,
        recent_block_weights=[MIN_PENALTY_FREE_WEIGHT] * 100,
        probe_fee_per_byte=20_000,
        probe_weight=1500,
        base_reward=float(TAIL_EMISSION_ATOMIC),
    )
    assert blocks == 1
    assert capped is False


def test_classify_fee_tier_boundaries() -> None:
    fees = (20, 100, 500, 20_000)
    assert classify_fee_tier(20, fees) == "slow"
    assert classify_fee_tier(100, fees) == "normal"
    assert classify_fee_tier(500, fees) == "fast"
    assert classify_fee_tier(20_000, fees) == "fastest"


def test_stochastic_next_block_boundaries_match_erlang() -> None:
    # As t* -> inf, reduces to Erlang(1); at t* = 0, reduces to Erlang(2)
    assert abs(stochastic_next_block_quantile_minutes(0.90, 1e9, 120.0) - erlang_quantile_minutes(0.90, 1, 120.0)) < 0.02
    assert abs(stochastic_next_block_quantile_minutes(0.90, 0.0, 120.0) - erlang_quantile_minutes(0.90, 2, 120.0)) < 0.02
    assert abs(stochastic_next_block_quantile_minutes(0.50, 0.0, 120.0) - erlang_quantile_minutes(0.50, 2, 120.0)) < 0.02


def test_active_traffic_differentiates_slow_even_right_after_block() -> None:
    """When recent 2h blocks average 180 kB, Slow carries real spillover risk even below 300 kB."""
    fee_est = FeeEstimate(base_fee_per_byte=20_000, fees_per_byte=(20_000, 80_000, 320_000, 4_000_000), quantization_mask=10_000)
    headers = _make_headers(100, weight=180_000, num_txes=60)
    # Typical mid-block mempool (80 txs = 120 kB, well below 300 kB)
    pool = [
        PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=30_000_000, receive_time=headers[-1].timestamp + 10)
        for i in range(80)
    ]
    ctx = HistoricalContext(
        ewma_tier_shares=(0.66, 0.21, 0.12, 0.01),
        ewma_tier_spill_probs=(0.24, 0.01, 0.0, 0.0),
        prev_status_level="smooth",
    )
    snap = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=headers[-1].timestamp + 60,
        context=ctx,
    )
    assert snap.status_level == "smooth"
    assert snap.tiers["slow"].est_blocks == 1
    assert snap.tiers["slow"].spill_prob >= 0.15
    assert snap.tiers["slow"].p90_min > snap.tiers["normal"].p90_min + 1.0
    assert snap.tiers["normal"].p90_min <= 4.7
    assert snap.tiers["slow"].p90_min >= snap.tiers["normal"].p90_min >= snap.tiers["fast"].p90_min


def test_passive_slow_block_buildup_does_not_false_alarm_busy() -> None:
    """A 5-minute Poisson gap passively accumulating 270 kB under normal traffic stays smooth."""
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 100, 500, 20_000), quantization_mask=10_000)
    headers = _make_headers(100, weight=120_000, num_txes=40)
    # 5 minutes since last block -> ~270 kB accumulated passively (~180 txs * 1500 B)
    pool = [
        PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=30_000, receive_time=headers[-1].timestamp + i)
        for i in range(180)
    ]
    snap = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=headers[-1].timestamp + 300,
    )
    assert snap.status_level == "smooth"
    assert snap.tiers["normal"].est_blocks == 1


def test_status_hysteresis_prevents_threshold_flicker() -> None:
    """At 75% block load, smooth stays smooth while previously busy stays busy until < 72%."""
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 100, 500, 20_000), quantization_mask=10_000)
    # 225 kB / 300 kB = 75% load
    headers = _make_headers(100, weight=225_000, num_txes=70)
    pool = [
        PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=150_000, receive_time=headers[-1].timestamp + 10)
        for i in range(10)
    ]
    now = headers[-1].timestamp + 30
    snap_from_smooth = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=now,
        context=HistoricalContext(prev_status_level="smooth"),
    )
    snap_from_busy = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=now,
        context=HistoricalContext(prev_status_level="busy"),
    )
    assert snap_from_smooth.status_level == "smooth"
    assert snap_from_busy.status_level == "busy"


def test_optimized_simulation_matches_unpruned_reference() -> None:
    """Verify early-exit pruning in simulate_tier_eta_blocks is mathematically exact."""
    import random
    import statistics
    from collections import deque
    from app.eta_engine import COINBASE_OVERHEAD_BYTES, DEFAULT_TYPICAL_TX_WEIGHT

    def naive_sim(
        mempool_txs: list[PoolTransaction],
        recent_block_weights: list[int],
        probe_fee_per_byte: int,
        probe_weight: int,
        base_reward: float,
        incoming_weight_per_block: float = 0.0,
        incoming_fee_per_byte: float = 0.0,
    ) -> tuple[int, bool]:
        probe_fee = int(math.ceil(probe_fee_per_byte * probe_weight))
        queue = [(tx.fee_per_byte, 1, tx.fee, tx.weight, False) for tx in mempool_txs if tx.weight > 0 and not tx.double_spend_seen]
        queue.append((probe_fee / probe_weight, 0, probe_fee, probe_weight, True))
        window = deque(recent_block_weights[-100:], maxlen=100)
        while len(window) < 100:
            window.appendleft(recent_block_weights[0])
        for block_idx in range(1, 61):
            if block_idx >= 2 and incoming_weight_per_block >= DEFAULT_TYPICAL_TX_WEIGHT and incoming_fee_per_byte > 0:
                n_new = min(50, int(incoming_weight_per_block // DEFAULT_TYPICAL_TX_WEIGHT))
                if n_new > 0:
                    tx_w = int(incoming_weight_per_block / n_new)
                    tx_f = int(math.ceil(incoming_fee_per_byte * tx_w))
                    for _ in range(n_new):
                        queue.append((tx_f / tx_w, 1, tx_f, tx_w, False))
            m_eff = max(float(MIN_PENALTY_FREE_WEIGHT), float(statistics.median(window)))
            w_max = 2.0 * m_eff
            queue.sort(key=lambda item: (item[0], item[1]), reverse=True)
            current_w = float(COINBASE_OVERHEAD_BYTES)
            remaining = []
            probe_included = False
            for item in queue:
                _, _, tx_fee, tx_w, is_probe = item
                next_w = current_w + tx_w
                if next_w > w_max:
                    remaining.append(item)
                    continue
                if next_w <= m_eff:
                    current_w = next_w
                    if is_probe:
                        probe_included = True
                else:
                    dp = block_penalty(next_w, m_eff, base_reward) - block_penalty(current_w, m_eff, base_reward)
                    if tx_fee >= dp:
                        current_w = next_w
                        if is_probe:
                            probe_included = True
                    else:
                        remaining.append(item)
            if probe_included:
                return block_idx, False
            window.append(int(current_w))
            queue = remaining
        return 60, True

    rng = random.Random(42)
    weights_hist = [300_000] * 100
    for _ in range(30):
        n_tx = rng.randint(50, 600)
        pool = []
        for i in range(n_tx):
            w = rng.choice([1000, 1400, 1500, 2200, 4500, 9000])
            rate = rng.choice([20, 80, 320, 4000, 20000])
            pool.append(PoolTransaction(f"t{i}", w, w * rate, 100))
        inc_w = rng.choice([0.0, 90_000.0])
        for probe_rate in (20, 80, 320, 4000):
            got = simulate_tier_eta_blocks(
                pool, weights_hist, probe_rate, 1500, float(TAIL_EMISSION_ATOMIC),
                incoming_weight_per_block=inc_w, incoming_fee_per_byte=80.0,
            )
            exp = naive_sim(
                pool, weights_hist, probe_rate, 1500, float(TAIL_EMISSION_ATOMIC),
                incoming_weight_per_block=inc_w, incoming_fee_per_byte=80.0,
            )
            assert got == exp


def test_non_positive_target_block_time_is_clamped() -> None:
    info = NetworkInfo(
        height=3_500_000,
        top_block_hash="a" * 64,
        difficulty=350_000_000_000,
        target_block_time_s=-10,
        tx_pool_size=0,
        block_weight_limit=600_000,
        block_weight_median=300_000,
        synchronized=True,
        nettype="mainnet",
        version="0.18.5.5",
    )
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 100, 500, 20_000), quantization_mask=10_000)
    snap = compute_snapshot(info, fee_est, _make_headers(30), [], now_ts=1_750_012_000)
    assert snap.tiers["normal"].p90_min > 0


def test_stats_fallback_preserves_tx_count_and_realistic_fee_probe() -> None:
    """When stats_fallback compresses 50k spam txs into 2k synthetic buckets, keep tx count and typical fee realistic."""
    info = NetworkInfo(
        height=3_500_000,
        top_block_hash="b" * 64,
        difficulty=350_000_000_000,
        target_block_time_s=120,
        tx_pool_size=50_000,
        block_weight_limit=600_000,
        block_weight_median=300_000,
        synchronized=True,
        nettype="mainnet",
        version="0.18.5.5",
    )
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 80, 320, 4_000), quantization_mask=10_000)
    # 2,000 synthetic buckets representing 50,000 txs of 1,500 B each (75 MB total -> 37,500 B per synthetic bucket)
    synth_pool = [PoolTransaction(f"synthetic-{i}", 37_500, 37_500 * 20, 1_750_000_000 + i) for i in range(2_000)]
    snap = compute_snapshot(info, fee_est, _make_headers(30), synth_pool, mempool_mode="stats_fallback", now_ts=1_750_012_000)

    assert snap.mempool_txs == 50_000
    assert snap.pool_buckets["slow"].tx_count == 50_000
    assert abs(snap.median_tx_weight_kb - (1500.0 / 1024.0)) < 0.05
    # Normal tier (80 atomic/B * 1500 B = 120,000 atomic = 0.00000012 XMR), NOT inflated by 37.5 kB bucket size
    assert snap.tiers["normal"].typical_fee_xmr == 0.00000012


def test_low_fee_large_txs_stay_smooth_and_recommend_normal() -> None:
    """56 large low-fee sweeps (~711 kB) at 33% block load stay smooth with Normal recommended."""
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 80, 320, 4_000), quantization_mask=10_000)
    headers = _make_headers(100, weight=100_000, num_txes=30)
    # 56 large 1x txs (~12.7 kB each = ~711 kB total)
    pool = [
        PoolTransaction(tx_hash=f"sweep{i}", weight=13_000, fee=13_000 * 20, receive_time=headers[-1].timestamp + 10)
        for i in range(56)
    ]
    snap = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=headers[-1].timestamp + 60,
    )
    assert snap.tiers["slow"].est_blocks >= 3
    assert snap.tiers["normal"].est_blocks == 1
    assert snap.status_level == "smooth"
    assert snap.recommended_tier == "normal"
    assert snap.recommendation_code == "slow_queued"


def test_peak_block_load_still_recommends_normal_when_normal_clears_next_block() -> None:
    """Even when 60-block EWMA load >= 105% (peak), if Normal confirms in 1 block with low spill, recommend Normal."""
    fee_est = FeeEstimate(base_fee_per_byte=20, fees_per_byte=(20, 80, 320, 4_000), quantization_mask=10_000)
    # 100 blocks: first 60 at 280k, last 40 at 340k -> M100=300k, EWMA60 > 315k (>105%)
    headers = _make_headers(60, weight=280_000, num_txes=80) + [
        BlockHeader(
            height=3_499_960 + i,
            hash=f"{60 + i:064x}",
            timestamp=1_750_000_000 + (60 + i) * 120,
            block_weight=340_000,
            block_size=340_000,
            num_txes=100,
            reward=TAIL_EMISSION_ATOMIC + 1_000_000_000,
            long_term_weight=340_000,
        )
        for i in range(40)
    ]
    # Current mempool is light
    pool = [
        PoolTransaction(tx_hash=f"tx{i}", weight=1500, fee=1500 * 80, receive_time=headers[-1].timestamp + 10)
        for i in range(10)
    ]
    snap = compute_snapshot(
        info=_make_info(tx_pool_size=len(pool)),
        fee_est=fee_est,
        headers=headers,
        pool_txs=pool,
        now_ts=headers[-1].timestamp + 30,
    )
    assert snap.block_usage_pct >= 105.0
    assert snap.status_level == "congested"
    assert snap.tiers["normal"].est_blocks == 1
    assert snap.recommended_tier == "normal"
    assert snap.recommendation_code == "busy_normal_1blk"
