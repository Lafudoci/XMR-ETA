"""Optional lightweight XMR -> USD / TWD price feed with multi-provider fallback.

Strictly decoupled from blockchain ETA collection: if external price APIs are
unreachable or disabled (PRICE_FEED_ENABLED=false), XMR-ETA continues operating
normally with zero impact on core ETA or RPC telemetry.
"""

from __future__ import annotations

import json
import logging
import math
import time
from dataclasses import asdict, dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

MAX_PRICE_RESPONSE_BYTES = 128 * 1024  # 128 KB ceiling for external price APIs
DEFAULT_QUOTE_MAX_AGE_S = 86_400  # expire stale cached quotes after 24 hours


@dataclass(frozen=True)
class PriceQuote:
    usd: float
    twd: float
    source: str
    updated_ts: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PriceFeedClient:
    """Fetches and caches XMR/USD and XMR/TWD reference prices gently (default every 10m)."""

    def __init__(
        self,
        enabled: bool = True,
        refresh_interval_s: int = 600,
        timeout_s: float = 10.0,
        quote_max_age_s: int = DEFAULT_QUOTE_MAX_AGE_S,
    ) -> None:
        self.enabled = enabled
        self.refresh_interval_s = max(60, refresh_interval_s)
        self.retry_interval_s = min(60, self.refresh_interval_s)
        self.quote_max_age_s = max(300, int(quote_max_age_s))
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(max(1.0, float(timeout_s))),
            headers={"Accept": "application/json", "User-Agent": "XMR-ETA/2.0"},
            follow_redirects=False,
            limits=httpx.Limits(max_connections=5, max_keepalive_connections=2),
        )
        self.latest_quote: PriceQuote | None = None
        self._last_attempt_ts: float = 0.0
        self._last_attempt_ok: bool = False

    async def aclose(self) -> None:
        await self._client.aclose()

    def is_quote_expired(self, quote: PriceQuote | None = None, now_ts: int | None = None) -> bool:
        q = quote if quote is not None else self.latest_quote
        if q is None:
            return True
        now = int(now_ts if now_ts is not None else time.time())
        return (now - q.updated_ts) > self.quote_max_age_s

    async def _get_json_capped(self, url: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        chunks: list[bytes] = []
        total = 0
        async with self._client.stream("GET", url, params=params) as resp:
            resp.raise_for_status()
            cl = resp.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > MAX_PRICE_RESPONSE_BYTES:
                raise ValueError(f"Price feed response too large ({cl} bytes)")
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > MAX_PRICE_RESPONSE_BYTES:
                    raise ValueError(f"Price feed response exceeded {MAX_PRICE_RESPONSE_BYTES} bytes")
                chunks.append(chunk)
        data = json.loads(b"".join(chunks).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Price feed returned non-object JSON")
        return data

    async def refresh_if_due(self, force: bool = False) -> PriceQuote | None:
        if not self.enabled:
            return None
        now = time.time()
        min_wait = self.refresh_interval_s if self._last_attempt_ok else self.retry_interval_s
        if not force and self._last_attempt_ts > 0 and (now - self._last_attempt_ts) < min_wait:
            return self.latest_quote

        self._last_attempt_ts = now
        quote = await self._fetch_coingecko()
        if quote is None:
            quote = await self._fetch_kraken_plus_fx()

        if quote is not None:
            self.latest_quote = quote
            self._last_attempt_ok = True
            logger.info(
                "Updated XMR reference price (%s): $%.2f USD / NT$%.0f TWD",
                quote.source,
                quote.usd,
                quote.twd,
            )
        else:
            self._last_attempt_ok = False
            logger.warning("Failed to refresh XMR fiat price; keeping previous cached quote")
        return self.latest_quote

    async def _fetch_coingecko(self) -> PriceQuote | None:
        url = "https://api.coingecko.com/api/v3/simple/price"
        try:
            body = await self._get_json_capped(url, params={"ids": "monero", "vs_currencies": "usd,twd"})
            data = body.get("monero") or {}
            usd = float(data["usd"])
            twd = float(data["twd"])
            if math.isfinite(usd) and math.isfinite(twd) and usd > 0 and twd > 0:
                return PriceQuote(
                    usd=round(usd, 2),
                    twd=round(twd, 2),
                    source="coingecko",
                    updated_ts=int(time.time()),
                )
        except Exception as exc:
            logger.debug("CoinGecko price fetch failed: %s", exc)
        return None

    async def _fetch_kraken_plus_fx(self) -> PriceQuote | None:
        try:
            k_body = await self._get_json_capped(
                "https://api.kraken.com/0/public/Ticker",
                params={"pair": "XMRUSD"},
            )
            k_result = k_body.get("result") or {}
            if not k_result:
                return None
            ticker = next(iter(k_result.values()))
            usd = float(ticker["c"][0])
            if not (math.isfinite(usd) and usd > 0):
                return None

            fx_body = await self._get_json_capped("https://open.er-api.com/v6/latest/USD")
            twd_rate = float((fx_body.get("rates") or {}).get("TWD", 0))
            if not (math.isfinite(twd_rate) and twd_rate > 0):
                return None

            return PriceQuote(
                usd=round(usd, 2),
                twd=round(usd * twd_rate, 2),
                source="kraken+fx",
                updated_ts=int(time.time()),
            )
        except Exception as exc:
            logger.debug("Kraken+FX price fetch failed: %s", exc)
        return None
