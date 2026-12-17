"""嵌入提供者：把一段文本变成一个向量。

The retrieval layer has two channels.  The inverted index finds the
documents that contain the words of the question; the vector channel
finds the documents that are *about* the same thing.  Which vector that
is depends on the provider, and that is the point of the interface: the
product must be able to run on a machine with no model endpoint at all,
and it must be able to use a real embedding model when one is
configured.

Two things are therefore non-negotiable for a provider:

* it is **deterministic** -- the same text must produce the same vector
  on every machine and in every process, otherwise the corpus could not
  be rebuilt and compared with what is stored;
* it is **offline-capable** -- the default provider must work without a
  network call, without an API key and without a GPU.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

__all__ = ["EmbeddingProvider", "EmbeddingError"]


class EmbeddingError(RuntimeError):
    """The vector of a text could not be produced."""


@runtime_checkable
class EmbeddingProvider(Protocol):
    """What the retrieval layer needs from an embedding."""

    #: The name of the provider.  It is written next to every vector, so
    #: that vectors of two different providers are never compared.
    name: str

    #: The length of the vectors this provider produces.
    dimension: int

    #: Whether the provider can tell that two texts mean the same thing
    #: without using the same words.
    #:
    #: This is the difference between a *lexical* view of the text and
    #: a *semantic* one, and it decides what the vector channel is
    #: worth.  A hashed projection of the term vector (the offline
    #: default) scores "灰度发布" and "分批放量" at 0.04 -- the same
    #: idea, no similarity -- so a channel built on it can only find
    #: what the inverted index already found.  A trained model scores
    #: them above 0.8, and the channel then reaches documents the words
    #: of the question do not appear in.
    #:
    #: The retrieval layer reads this flag to decide whether the vector
    #: channel is worth running at all; a provider that cannot provide
    #: semantics does not get a channel that only costs time.
    semantic: bool

    def embed(self, texts: list[str]) -> list[list[float]]:
        """The vector of every text, in the same order."""
        ...
