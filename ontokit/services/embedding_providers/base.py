"""Base class for embedding providers."""

from abc import ABC, abstractmethod
from typing import Any


def add_billed_tokens(total: int | None, payload: Any) -> int | None:
    """Add one response's reported token count; None once any response lacks one."""
    usage = payload.get("usage") if isinstance(payload, dict) else None
    tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    if total is None or not isinstance(tokens, int) or tokens <= 0:
        return None
    return total + tokens


class EmbeddingProvider(ABC):
    # What the provider reported for the latest call, or None if it reported nothing.
    billed_tokens: int | None = None

    @property
    @abstractmethod
    def dimensions(self) -> int: ...

    @property
    @abstractmethod
    def provider_name(self) -> str: ...

    @property
    @abstractmethod
    def model_id(self) -> str: ...

    @abstractmethod
    async def embed_text(self, text: str) -> list[float]: ...

    @abstractmethod
    async def embed_batch(self, texts: list[str]) -> list[list[float]]: ...
