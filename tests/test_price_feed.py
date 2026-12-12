"""Unit tests for the optional XMR -> USD / TWD price feed client."""

from __future__ import annotations

import asyncio

import httpx

from app.price_feed import PriceFeedClient


def test_price_feed_coingecko_primary() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "coingecko.com" in str(request.url):
            return httpx.Response(200, json={"monero": {"usd": 310.5, "twd": 9980.0}})
        return httpx.Response(500)

    async def run() -> None:
        client = PriceFeedClient(enabled=True, refresh_interval_s=600)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            q = await client.refresh_if_due(force=True)
            assert q is not None
            assert q.usd == 310.5
            assert q.twd == 9980.0
            assert q.source == "coingecko"
        finally:
            await client.aclose()

    asyncio.run(run())


def test_price_feed_kraken_fallback() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "coingecko.com" in url:
            return httpx.Response(429, text="rate limited")
        if "kraken.com" in url:
            return httpx.Response(200, json={"error": [], "result": {"XXMRZUSD": {"c": ["300.00", "1.0"]}}})
        if "open.er-api.com" in url:
            return httpx.Response(200, json={"rates": {"TWD": 32.0}})
        return httpx.Response(404)

    async def run() -> None:
        client = PriceFeedClient(enabled=True, refresh_interval_s=600)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            q = await client.refresh_if_due(force=True)
            assert q is not None
            assert q.usd == 300.0
            assert q.twd == 9600.0
            assert q.source == "kraken+fx"
        finally:
            await client.aclose()

    asyncio.run(run())


def test_price_feed_disabled_returns_none() -> None:
    async def run() -> None:
        client = PriceFeedClient(enabled=False)
        try:
            assert await client.refresh_if_due(force=True) is None
        finally:
            await client.aclose()

    asyncio.run(run())


def test_price_feed_rejects_oversized_response_and_tracks_expiry() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{" + b" " * 200_000 + b"}")

    async def run() -> None:
        client = PriceFeedClient(enabled=True, refresh_interval_s=600, quote_max_age_s=3600)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            assert await client.refresh_if_due(force=True) is None
            assert client.is_quote_expired() is True
            from app.price_feed import PriceQuote

            old_q = PriceQuote(usd=300.0, twd=9600.0, source="coingecko", updated_ts=1_000)
            assert client.is_quote_expired(old_q, now_ts=10_000) is True
            assert client.is_quote_expired(old_q, now_ts=2_000) is False
        finally:
            await client.aclose()

    asyncio.run(run())


def test_price_feed_rejects_non_finite_values() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "coingecko.com" in str(request.url):
            return httpx.Response(200, json={"monero": {"usd": "Infinity", "twd": "9600"}})
        if "kraken.com" in str(request.url):
            return httpx.Response(200, json={"result": {"XXMRZUSD": {"c": ["NaN", "1.0"]}}})
        return httpx.Response(404)

    async def run() -> None:
        client = PriceFeedClient(enabled=True, refresh_interval_s=600)
        client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            assert await client.refresh_if_due(force=True) is None
        finally:
            await client.aclose()

    asyncio.run(run())
