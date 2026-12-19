"""Fail-closed model pricing tests."""

import json
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest

from ontokit.services.llm import pricing


@pytest.fixture(autouse=True)
def reset_pricing_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing, "_pricing_cache", None)
    monkeypatch.setattr(pricing, "_pricing_fetched_at", 0.0)
    monkeypatch.setattr(pricing, "_pricing_fetch_failed_at", 0.0)


@pytest.mark.asyncio
async def test_unknown_model_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing, "_pricing_cache", {"known": (0.1, 0.2)})
    monkeypatch.setattr(pricing, "_pricing_fetched_at", time.time())

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("unknown-paid-model")


@pytest.mark.asyncio
async def test_fetch_failure_is_negative_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    fetch = AsyncMock(side_effect=lambda: setattr(pricing, "_pricing_fetch_failed_at", time.time()))
    monkeypatch.setattr(pricing, "_fetch_and_cache", fetch)

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("unknown")
    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("unknown")

    fetch.assert_awaited_once()


# ---------------------------------------------------------------------------
# Fetch, parse, and lookup behavior (network mocked via httpx.MockTransport)
# ---------------------------------------------------------------------------


def _install_transport(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> list[httpx.Request]:
    """Route every AsyncClient the pricing module builds through ``handler``."""
    seen: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(recording)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(pricing.httpx, "AsyncClient", factory)
    return seen


def _json_response(payload: Any, status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _req: httpx.Response(status, json=payload)


@pytest.mark.asyncio
async def test_fetch_populates_cache_and_returns_exact_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install_transport(
        monkeypatch,
        _json_response(
            {
                "gpt-4o": {"input_cost_per_token": 2.5e-6, "output_cost_per_token": 1e-5},
                "sample_spec": "not a dict",
            }
        ),
    )

    assert await pricing.get_model_pricing("gpt-4o") == (2.5e-6, 1e-5)
    assert len(seen) == 1
    assert str(seen[0].url) == pricing.LITELLM_PRICING_URL
    assert pricing._pricing_fetch_failed_at == 0.0
    assert pricing.get_pricing_cache_age() is not None


@pytest.mark.asyncio
async def test_valid_cache_skips_refetch(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install_transport(
        monkeypatch,
        _json_response({"m": {"input_cost_per_token": 1, "output_cost_per_token": 2}}),
    )

    await pricing.get_model_pricing("m")
    await pricing.get_model_pricing("m")

    assert len(seen) == 1


@pytest.mark.asyncio
async def test_expired_cache_triggers_refetch(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install_transport(
        monkeypatch,
        _json_response({"m": {"input_cost_per_token": 3, "output_cost_per_token": 4}}),
    )
    monkeypatch.setattr(pricing, "_pricing_cache", {"m": (1.0, 2.0)})
    monkeypatch.setattr(pricing, "_pricing_fetched_at", time.time() - pricing.CACHE_TTL_SECONDS - 1)

    assert await pricing.get_model_pricing("m") == (3.0, 4.0)
    assert len(seen) == 1


@pytest.mark.asyncio
async def test_provider_prefixed_entries_also_index_short_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_transport(
        monkeypatch,
        _json_response(
            {
                "openai/gpt-x": {"input_cost_per_token": 1e-6, "output_cost_per_token": 2e-6},
                "anthropic/claude-x": {"input_cost_per_token": 3e-6, "output_cost_per_token": 4e-6},
            }
        ),
    )

    assert await pricing.get_model_pricing("gpt-x") == (1e-6, 2e-6)
    assert await pricing.get_model_pricing("openai/gpt-x") == (1e-6, 2e-6)
    assert await pricing.get_model_pricing("claude-x") == (3e-6, 4e-6)


@pytest.mark.asyncio
async def test_exact_entry_beats_earlier_short_alias(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_transport(
        monkeypatch,
        _json_response(
            {
                "azure/gpt-y": {"input_cost_per_token": 9, "output_cost_per_token": 9},
                "gpt-y": {"input_cost_per_token": 1, "output_cost_per_token": 2},
            }
        ),
    )

    assert await pricing.get_model_pricing("gpt-y") == (1.0, 2.0)


@pytest.mark.asyncio
async def test_short_alias_does_not_overwrite_earlier_exact_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_transport(
        monkeypatch,
        _json_response(
            {
                "gpt-z": {"input_cost_per_token": 1, "output_cost_per_token": 2},
                "azure/gpt-z": {"input_cost_per_token": 9, "output_cost_per_token": 9},
            }
        ),
    )

    assert await pricing.get_model_pricing("gpt-z") == (1.0, 2.0)
    assert await pricing.get_model_pricing("azure/gpt-z") == (9.0, 9.0)


@pytest.mark.asyncio
async def test_lookup_strips_unknown_provider_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing, "_pricing_cache", {"gpt-4o": (1.0, 2.0)})
    monkeypatch.setattr(pricing, "_pricing_fetched_at", time.time())

    assert await pricing.get_model_pricing("openrouter/gpt-4o") == (1.0, 2.0)


@pytest.mark.asyncio
async def test_lookup_strips_only_first_prefix_segment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pricing, "_pricing_cache", {"gpt-4o": (1.0, 2.0)})
    monkeypatch.setattr(pricing, "_pricing_fetched_at", time.time())

    with pytest.raises(pricing.PricingUnavailableError, match="a/b/gpt-4o"):
        await pricing.get_model_pricing("a/b/gpt-4o")


@pytest.mark.asyncio
async def test_numeric_strings_are_coerced(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_transport(
        monkeypatch,
        _json_response({"m": {"input_cost_per_token": "0.5", "output_cost_per_token": "1.5"}}),
    )

    assert await pricing.get_model_pricing("m") == (0.5, 1.5)


@pytest.mark.asyncio
async def test_zero_price_is_accepted_for_free_models(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_transport(
        monkeypatch,
        _json_response({"free": {"input_cost_per_token": 0, "output_cost_per_token": 0.0}}),
    )

    assert await pricing.get_model_pricing("free") == (0.0, 0.0)


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({"output_cost_per_token": 1}, id="missing-input"),
        pytest.param({"input_cost_per_token": 1}, id="missing-output"),
        pytest.param({"input_cost_per_token": None, "output_cost_per_token": 1}, id="null"),
        pytest.param({"input_cost_per_token": "abc", "output_cost_per_token": 1}, id="string"),
        pytest.param({"input_cost_per_token": [1], "output_cost_per_token": 1}, id="list"),
        pytest.param({"input_cost_per_token": True, "output_cost_per_token": 1}, id="bool"),
        pytest.param({"input_cost_per_token": -1e-6, "output_cost_per_token": 1}, id="negative"),
        pytest.param({"input_cost_per_token": 1, "output_cost_per_token": "nan"}, id="nan"),
        pytest.param({"input_cost_per_token": "inf", "output_cost_per_token": 1}, id="inf"),
    ],
)
@pytest.mark.asyncio
async def test_unusable_price_entries_fail_closed(
    monkeypatch: pytest.MonkeyPatch, entry: dict[str, Any]
) -> None:
    _install_transport(
        monkeypatch,
        _json_response(
            {"bad": entry, "good": {"input_cost_per_token": 1, "output_cost_per_token": 2}}
        ),
    )

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("bad")
    assert await pricing.get_model_pricing("good") == (1.0, 2.0)


@pytest.mark.asyncio
async def test_literal_nan_in_json_payload_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    # Python's json module accepts the non-standard NaN/Infinity literals.
    body = '{"m": {"input_cost_per_token": NaN, "output_cost_per_token": Infinity}}'
    _install_transport(
        monkeypatch,
        lambda _req: httpx.Response(
            200, content=body, headers={"content-type": "application/json"}
        ),
    )

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("m")


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(_json_response({"error": "nope"}, status=503), id="http-503"),
        pytest.param(
            lambda _req: httpx.Response(200, content=b"<html>not json</html>"), id="not-json"
        ),
        pytest.param(_json_response(["a", "list"]), id="json-array"),
        pytest.param(_json_response("string"), id="json-string"),
    ],
)
@pytest.mark.asyncio
async def test_bad_fetch_records_failure_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch, handler: Callable[[httpx.Request], httpx.Response]
) -> None:
    _install_transport(monkeypatch, handler)

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("gpt-4o")

    assert pricing._pricing_cache is None
    assert pricing._pricing_fetch_failed_at > 0
    assert pricing.get_pricing_cache_age() is None


@pytest.mark.asyncio
async def test_transport_error_records_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    _install_transport(monkeypatch, boom)

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("gpt-4o")
    assert pricing._pricing_fetch_failed_at > 0


@pytest.mark.asyncio
async def test_failed_refresh_keeps_stale_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    stale_at = time.time() - pricing.CACHE_TTL_SECONDS - 10
    monkeypatch.setattr(pricing, "_pricing_cache", {"m": (1.0, 2.0)})
    monkeypatch.setattr(pricing, "_pricing_fetched_at", stale_at)
    seen = _install_transport(monkeypatch, _json_response({}, status=500))

    assert await pricing.get_model_pricing("m") == (1.0, 2.0)
    # Within the failure window the stale cache serves without another fetch.
    assert await pricing.get_model_pricing("m") == (1.0, 2.0)
    assert len(seen) == 1
    assert pricing._pricing_fetched_at == stale_at


@pytest.mark.asyncio
async def test_retry_after_failure_window_and_success_clears_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        pricing,
        "_pricing_fetch_failed_at",
        time.time() - pricing.FAILURE_CACHE_TTL_SECONDS - 1,
    )
    seen = _install_transport(
        monkeypatch,
        _json_response({"m": {"input_cost_per_token": 1, "output_cost_per_token": 2}}),
    )

    assert await pricing.get_model_pricing("m") == (1.0, 2.0)
    assert len(seen) == 1
    assert pricing._pricing_fetch_failed_at == 0.0


@pytest.mark.asyncio
async def test_empty_payload_caches_nothing_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install_transport(monkeypatch, _json_response({}))

    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("m")
    assert pricing._pricing_cache == {}
    assert pricing._pricing_fetch_failed_at == 0.0
    # An empty but successful fetch is still a fresh cache: no refetch storm.
    with pytest.raises(pricing.PricingUnavailableError):
        await pricing.get_model_pricing("m")
    assert len(seen) == 1


def test_cache_age_reports_fetch_time_in_utc(monkeypatch: pytest.MonkeyPatch) -> None:
    assert pricing.get_pricing_cache_age() is None
    monkeypatch.setattr(pricing, "_pricing_fetched_at", 1_700_000_000.0)

    assert pricing.get_pricing_cache_age() == datetime.fromtimestamp(1_700_000_000.0, tz=UTC)


def test_payload_round_trips_through_json() -> None:
    # Guard: the fixture payload shape matches what LiteLLM publishes.
    raw = json.loads('{"m": {"input_cost_per_token": 1e-06, "output_cost_per_token": 2e-06}}')
    assert pricing._parse_price_pair(
        raw["m"]["input_cost_per_token"], raw["m"]["output_cost_per_token"]
    ) == (1e-06, 2e-06)
