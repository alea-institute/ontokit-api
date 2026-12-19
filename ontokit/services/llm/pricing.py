"""Dynamic model pricing via LiteLLM's public pricing database.

Ported from folio-enrich/backend/app/services/llm/pricing.py with adaptations
for ontokit-api's async style and audit-log use case (input + output cost per token).

The LiteLLM pricing JSON is fetched on first use, cached in memory for 7 days,
and falls back to stale cache if the fetch fails.
"""

from __future__ import annotations

import logging
import math
import time
from datetime import UTC, datetime
from typing import Any

import httpx

logger = logging.getLogger(__name__)

LITELLM_PRICING_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
)

CACHE_TTL_SECONDS = 7 * 24 * 60 * 60  # 7 days
FAILURE_CACHE_TTL_SECONDS = 5 * 60

# Module-level cache — maps model_id → (input_cost_per_token, output_cost_per_token)
_pricing_cache: dict[str, tuple[float, float]] | None = None
_pricing_fetched_at: float = 0.0
_pricing_fetch_failed_at: float = 0.0


class PricingUnavailableError(RuntimeError):
    """Raised when a paid model has no trustworthy price information."""


def _is_cache_valid() -> bool:
    return _pricing_cache is not None and (time.time() - _pricing_fetched_at) < CACHE_TTL_SECONDS


def _parse_price_pair(input_cost: Any, output_cost: Any) -> tuple[float, float] | None:
    """Return a (input, output) price pair, or None when either value is unusable.

    Rejects booleans, non-numeric strings, negatives, NaN, and infinities: any of
    those would let a paid call slip past a dollar cap or poison the cost total.
    """
    pair: list[float] = []
    for value in (input_cost, output_cost):
        if isinstance(value, bool):
            return None
        try:
            number = float(value)
        except (ValueError, TypeError):
            return None
        if not math.isfinite(number) or number < 0:
            return None
        pair.append(number)
    return pair[0], pair[1]


async def _fetch_and_cache() -> None:
    """Fetch the LiteLLM pricing JSON and populate the module-level cache."""
    global _pricing_cache, _pricing_fetch_failed_at, _pricing_fetched_at

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.get(LITELLM_PRICING_URL)
            resp.raise_for_status()
            raw: Any = resp.json()
        if not isinstance(raw, dict):
            raise ValueError(f"expected a JSON object, got {type(raw).__name__}")
    except Exception:
        logger.warning("Failed to fetch LiteLLM pricing data; using stale cache", exc_info=True)
        _pricing_fetch_failed_at = time.time()
        return  # keep existing stale cache (or None on first attempt)

    prices: dict[str, tuple[float, float]] = {}
    for model_id, info in raw.items():
        if not isinstance(info, dict):
            continue
        input_cost = info.get("input_cost_per_token")
        output_cost = info.get("output_cost_per_token")
        if input_cost is None or output_cost is None:
            continue
        entry = _parse_price_pair(input_cost, output_cost)
        if entry is None:
            continue
        prices[model_id] = entry
        # Also store without provider prefix (e.g. "openai/gpt-4o" → "gpt-4o")
        if "/" in model_id:
            short = model_id.split("/", 1)[1]
            if short not in prices:
                prices[short] = entry

    _pricing_cache = prices
    _pricing_fetched_at = time.time()
    _pricing_fetch_failed_at = 0.0
    logger.info("Loaded LiteLLM pricing for %d models", len(prices))


async def get_model_pricing(model: str) -> tuple[float, float]:
    """Return (input_cost_per_token, output_cost_per_token) for the given model ID.

    Raises PricingUnavailableError when the model is unknown or pricing cannot
    be fetched. Treating an unpriced paid call as free defeats every dollar cap.
    """
    recent_failure = _pricing_fetch_failed_at and (
        time.time() - _pricing_fetch_failed_at < FAILURE_CACHE_TTL_SECONDS
    )
    if not _is_cache_valid() and not recent_failure:
        await _fetch_and_cache()

    if _pricing_cache:
        # Exact match first
        if model in _pricing_cache:
            return _pricing_cache[model]
        # Try with provider prefix stripped
        if "/" in model:
            short = model.split("/", 1)[1]
            if short in _pricing_cache:
                return _pricing_cache[short]

    raise PricingUnavailableError(f"Pricing unavailable for model {model!r}")


def get_pricing_cache_age() -> datetime | None:
    """Return the UTC datetime when pricing was last fetched, or None."""
    if _pricing_fetched_at == 0.0:
        return None
    return datetime.fromtimestamp(_pricing_fetched_at, tz=UTC)
