"""The embedding registry: which provider the retrieval layer uses.

The provider is chosen by name, so an installation can switch between
the offline default and a real model without a code change.  The name is
written next to every stored vector, because vectors of two providers
live in two different spaces and must never be compared.
"""
from __future__ import annotations

from functools import lru_cache

from ...settings import settings
from .base import EmbeddingError, EmbeddingProvider
from .local import DEFAULT_DIMENSION, LocalHashEmbedding
from .remote import RemoteEmbedding

__all__ = [
    "DEFAULT_DIMENSION",
    "EmbeddingError",
    "EmbeddingProvider",
    "LocalHashEmbedding",
    "RemoteEmbedding",
    "available_providers",
    "default_provider",
    "get_provider",
]


def available_providers() -> list[str]:
    """The provider names this installation can use."""
    names = ["local-hash-v1"]
    if settings.llm_api_key and settings.embedding_model:
        names.append("remote-openai")
    return names


@lru_cache(maxsize=8)
def get_provider(name: str = "") -> EmbeddingProvider:
    """The provider with this name; the configured one when the name is empty."""
    chosen = name or settings.embedding_provider
    if chosen == "remote-openai":
        if not settings.llm_api_key or not settings.embedding_model:
            raise EmbeddingError(
                "远端嵌入未配置：请设置 MINUTESTRACE_LLM_API_KEY 与 MINUTESTRACE_EMBEDDING_MODEL"
            )
        return RemoteEmbedding(
            base_url=settings.llm_base_url,
            api_key=settings.llm_api_key,
            model=settings.embedding_model,
            dimension=settings.embedding_dimension or DEFAULT_DIMENSION,
            timeout=settings.embedding_timeout_seconds,
        )
    if chosen != "local-hash-v1":
        raise EmbeddingError(f"未知的嵌入提供者：{chosen}")
    return LocalHashEmbedding(settings.embedding_dimension or DEFAULT_DIMENSION)


def default_provider() -> EmbeddingProvider:
    """The provider of the installation.

    A remote provider that is configured but unreachable must not take
    the retrieval down: the offline default is used instead, and the
    name of the provider that actually ran is part of the answer, so an
    operator can see which one it was.
    """
    try:
        return get_provider()
    except EmbeddingError:
        return get_provider("local-hash-v1")
