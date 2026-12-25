"""Voyage embedding provider tests. Every HTTP call goes through httpx.MockTransport."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ontokit.services.embedding_providers import get_embedding_provider
from ontokit.services.embedding_providers import voyage_provider as voyage_module
from ontokit.services.embedding_providers.voyage_provider import VoyageEmbeddingProvider

Handler = Callable[[httpx.Request], httpx.Response]


def _install(monkeypatch: pytest.MonkeyPatch, handler: Handler) -> list[httpx.Request]:
    """Route every AsyncClient the provider builds through ``handler``; record requests."""
    seen: list[httpx.Request] = []
    real_client = httpx.AsyncClient

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(recording)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(voyage_module.httpx, "AsyncClient", factory)
    return seen


def _echo_handler(request: httpx.Request) -> httpx.Response:
    """Return one embedding per input, in reverse order, encoding the input's length."""
    inputs = json.loads(request.content)["input"]
    data = [
        {"index": i, "embedding": [float(len(text)), float(i)]} for i, text in enumerate(inputs)
    ]
    return httpx.Response(200, json={"data": list(reversed(data))})


def _body(payload: Any, status: int = 200) -> Handler:
    return lambda _req: httpx.Response(status, json=payload)


# --- construction and metadata ------------------------------------------------


@pytest.mark.parametrize("key", [None, ""])
def test_missing_api_key_is_rejected(key: str | None) -> None:
    with pytest.raises(ValueError, match="Voyage API key is required"):
        VoyageEmbeddingProvider("voyage-3", key)


# From https://docs.voyageai.com/docs/embeddings: voyage-3-lite has 512 and no other size.
@pytest.mark.parametrize(
    ("model", "dimensions"), [("voyage-3-lite", 512), ("voyage-3", 1024), ("voyage-code-3", 1024)]
)
def test_known_models_report_dimensions_and_identity(model: str, dimensions: int) -> None:
    provider = VoyageEmbeddingProvider(model, "k")

    assert provider.dimensions == dimensions
    assert provider.provider_name == "voyage"
    assert provider.model_id == model


def test_default_model_and_unknown_model_dimensions() -> None:
    assert VoyageEmbeddingProvider(api_key="k").model_id == "voyage-3-lite"
    assert VoyageEmbeddingProvider("voyage-future", "k").dimensions == 1024


def test_factory_builds_voyage_provider() -> None:
    provider = get_embedding_provider("voyage", "voyage-3", "k")

    assert isinstance(provider, VoyageEmbeddingProvider)
    assert provider.model_id == "voyage-3"


# --- happy paths ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_embed_batch_sends_expected_request_and_restores_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _install(monkeypatch, _echo_handler)
    provider = VoyageEmbeddingProvider("voyage-3", "secret-key")

    result = await provider.embed_batch(["a", "bbb", "cc"])

    assert result == [[1.0, 0.0], [3.0, 1.0], [2.0, 2.0]]
    assert len(seen) == 1
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.voyageai.com/v1/embeddings"
    assert request.headers["Authorization"] == "Bearer secret-key"
    assert request.headers["Content-Type"] == "application/json"
    assert json.loads(request.content) == {"input": ["a", "bbb", "cc"], "model": "voyage-3"}


@pytest.mark.asyncio
async def test_embed_text_returns_single_vector(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _echo_handler)

    vector = await VoyageEmbeddingProvider("voyage-3-lite", "k").embed_text("hello")

    assert vector == [5.0, 0.0]
    assert json.loads(seen[0].content)["input"] == ["hello"]


@pytest.mark.asyncio
async def test_empty_batch_makes_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _echo_handler)

    assert await VoyageEmbeddingProvider("voyage-3", "k").embed_batch([]) == []
    assert seen == []


@pytest.mark.asyncio
async def test_large_input_is_split_into_batches_of_128(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _echo_handler)
    texts = ["x" * (i % 7 + 1) for i in range(300)]

    result = await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(texts)

    assert [len(json.loads(r.content)["input"]) for r in seen] == [128, 128, 44]
    assert len(result) == 300
    # Each vector lines up with its own input across batch boundaries.
    assert [vec[0] for vec in result] == [float(len(t)) for t in texts]
    assert result[128][1] == 0.0  # index restarts at each batch


@pytest.mark.asyncio
async def test_exactly_128_inputs_use_one_request(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _install(monkeypatch, _echo_handler)

    await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["t"] * 128)

    assert len(seen) == 1


# --- error paths ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_http_error_status_surfaces_code_and_body(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, lambda _req: httpx.Response(401, text="invalid key"))

    with pytest.raises(ValueError, match=r"^Voyage API error: 401 invalid key$") as info:
        await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["a"])
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


@pytest.mark.asyncio
async def test_transport_error_hides_details(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect to api.voyageai.com timed out", request=request)

    _install(monkeypatch, boom)

    with pytest.raises(ValueError, match=r"^Voyage API request failed: ConnectTimeout$"):
        await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["a"])


@pytest.mark.asyncio
async def test_failure_in_later_batch_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 2:
            return httpx.Response(429, text="rate limited")
        return _echo_handler(request)

    _install(monkeypatch, flaky)

    with pytest.raises(ValueError, match="429 rate limited"):
        await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["t"] * 200)


@pytest.mark.asyncio
async def test_count_mismatch_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _install(monkeypatch, _body({"data": [{"index": 0, "embedding": [1.0]}]}))

    with pytest.raises(ValueError, match="returned 1 embeddings for 2 inputs"):
        await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["a", "b"])


@pytest.mark.parametrize(
    "indexes",
    [
        pytest.param([0, 0], id="duplicate"),
        pytest.param([1, 2], id="shifted"),
        pytest.param([0, 5], id="out-of-range"),
        pytest.param([0, -1], id="negative"),
    ],
)
@pytest.mark.asyncio
async def test_bad_indexes_are_rejected(
    monkeypatch: pytest.MonkeyPatch, indexes: list[int]
) -> None:
    payload = {"data": [{"index": i, "embedding": [float(i)]} for i in indexes]}
    _install(monkeypatch, _body(payload))

    with pytest.raises(ValueError, match="indexes do not match the inputs"):
        await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["a", "b"])


@pytest.mark.parametrize(
    "handler",
    [
        pytest.param(lambda _req: httpx.Response(200, content=b"<html>"), id="not-json"),
        pytest.param(_body({"object": "list"}), id="missing-data"),
        pytest.param(_body({"data": [{"embedding": [1.0]}]}), id="missing-index"),
        pytest.param(_body({"data": None}), id="null-data"),
        pytest.param(_body(["not", "an", "object"]), id="array-body"),
    ],
)
@pytest.mark.asyncio
async def test_malformed_response_is_rejected(
    monkeypatch: pytest.MonkeyPatch, handler: Handler
) -> None:
    _install(monkeypatch, handler)

    with pytest.raises(ValueError, match="malformed response"):
        await VoyageEmbeddingProvider("voyage-3", "k").embed_batch(["a"])
