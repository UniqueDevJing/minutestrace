"""An optional provider that calls a real embedding model.

The product has an OpenAI-compatible endpoint for the LLM already (see
``app.ai``); DashScope and every other compatible gateway serves
``/embeddings`` next to ``/chat/completions``.  When an API key is
configured, this provider uses it.

It is **not** the default, for two reasons: a worker without a key
must still be able to build a corpus, and a network call in the middle
of a request path is a failure mode the retrieval layer should not
depend on.  When the endpoint is not configured, the caller falls back
to the offline provider instead of failing.
"""
from __future__ import annotations

from typing import Any, Sequence

import httpx

from .base import EmbeddingError

__all__ = ["RemoteEmbedding"]


class RemoteEmbedding:
    """An OpenAI-compatible ``/embeddings`` client."""

    name = "remote-openai"

    #: A trained model knows that two different wordings can mean the
    #: same thing.  That is what makes the vector channel worth a
    #: second pass over the corpus -- and the reason the retrieval
    #: layer runs it when this provider is configured.
    semantic = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        dimension: int = 1024,
        timeout: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.dimension = int(dimension)
        self.timeout = float(timeout)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        url = f"{self.base_url}/embeddings"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        payload = {"model": self.model, "input": list(texts)}
        try:
            response = httpx.post(url, headers=headers, json=payload, timeout=self.timeout)
            response.raise_for_status()
            body: dict[str, Any] = response.json()
        except Exception as exc:  # network, http, json -- one failure mode
            raise EmbeddingError(f"嵌入服务不可用：{exc}") from exc
        data = body.get("data") or []
        vectors: list[list[float]] = []
        for item in data:
            values = item.get("embedding") or []
            vectors.append([float(value) for value in values])
        if len(vectors) != len(texts):
            raise EmbeddingError("嵌入服务返回的向量数量与请求不一致")
        if vectors and len(vectors[0]) != self.dimension:
            self.dimension = len(vectors[0])
        return vectors
