"""The default embedding: a deterministic, offline, dependency-free one.

Why not a neural model?  Because the retrieval layer must work on a
machine that has no model endpoint: the corpus of an installation is
built by the worker, and a worker without an API key must still be able
to index what it has.  A provider that needs the network is available
(:mod:`app.infrastructure.embedding.remote`), but it is never the only
option.

What this provider *is*: a hashed random projection of the weighted term
vector of a text.  Each feature (a token of the shared tokenizer, and
each Chinese character as a weaker feature) is hashed into one of
``dimension`` buckets with a sign; the buckets are accumulated and the
result is normalised.  Two texts that share features end up with a high
cosine similarity, two texts that share nothing end up with a low one.

What this provider is **not**: a semantic model.  It cannot tell that
"灰度发布" and "分批放量" mean the same thing -- that needs a model, or
a corpus that has learned the relation itself.  The claim it makes is
the honest one: it is a *different* view of the same text than BM25,
which is what makes fusing the two worth doing.

The hashing is deliberately based on ``blake2b`` and not on Python's
``hash()``: the built-in hash is salted per process, so a vector built
by the worker could not be compared with one built by the API process.
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Mapping, Sequence

from ..tokenizer import tokenize

__all__ = [
    "DEFAULT_DIMENSION",
    "LocalHashEmbedding",
    "term_weights",
]

#: The length of the vectors.  128 buckets keep the scan over a large
#: corpus cheap in pure Python, which matters because numpy is not a
#: runtime dependency of this product.
DEFAULT_DIMENSION = 128

#: A Chinese character is a weaker feature than a token: it survives a
#: word boundary that a token does not, but it also matches far more
#: unrelated texts.
_UNIGRAM_WEIGHT = 0.35

#: The prefix keeps a single character from colliding with the token of
#: the same character that the tokenizer emits for one-character runs.
_UNIGRAM_PREFIX = "#u:"

_CJK = re.compile(r"[一-鿿]")


def term_weights(text: str) -> dict[str, float]:
    """The weighted features of a text.

    The weight of a feature is sub-linear in its frequency: the tenth
    occurrence of a term says much less about a document than the first
    one does.  The tokenizer is the same one the inverted index uses, so
    the two channels agree on what a "term" is -- a difference between
    them would make the fusion compare two different vocabularies.
    """
    counts: Counter[str] = Counter()
    for token in tokenize(text):
        counts[token] += 1
    for character in _CJK.findall(text or ""):
        counts[_UNIGRAM_PREFIX + character] += 1
    weights: dict[str, float] = {}
    for feature, count in counts.items():
        base = _UNIGRAM_WEIGHT if feature.startswith(_UNIGRAM_PREFIX) else 1.0
        weights[feature] = base * (1.0 + math.log(count))
    return weights


def _bucket(feature: str, dimension: int) -> tuple[int, float]:
    """The bucket and the sign of a feature.

    The digest is 16 bytes: the first eight decide the bucket, the ninth
    decides the sign.  Using two different parts of the digest keeps the
    sign independent of the bucket -- otherwise a feature would always
    add to the same side of the space.
    """
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=16).digest()
    value = int.from_bytes(digest[:8], "big")
    sign = 1.0 if digest[8] & 1 else -1.0
    return value % dimension, sign


class LocalHashEmbedding:
    """The offline default provider."""

    name = "local-hash-v1"

    #: The provider is a projection of the term vector, not a model of
    #: meaning: it recognises the same words and nothing else.  The
    #: retrieval layer reads this flag and does not run a second
    #: channel it knows cannot reach anything new.
    semantic = False

    def __init__(self, dimension: int = DEFAULT_DIMENSION) -> None:
        self.dimension = max(16, int(dimension))

    # -- the provider interface ---------------------------------------

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_terms(term_weights(text)) for text in texts]

    @staticmethod
    def weights(text: str) -> dict[str, float]:
        """The weighted features of a text.

        The retrieval layer uses this to fold the terms of a query
        expansion into the very same vector space the documents live
        in -- which is only possible because both sides are bags of
        weighted features.
        """
        return term_weights(text)

    def embed_terms(self, weighted_terms: Mapping[str, float]) -> list[float]:
        """The vector of a weighted bag of features."""
        vector = [0.0] * self.dimension
        for feature, weight in weighted_terms.items():
            if weight <= 0:
                continue
            index, sign = _bucket(feature, self.dimension)
            vector[index] += sign * weight
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0.0:
            return vector
        return [value / norm for value in vector]

    # -- the packed form ----------------------------------------------

    @staticmethod
    def pack(vector: Sequence[float]) -> bytes:
        """The vector as packed float32 bytes.

        The corpus is scanned on every query, so the stored form is
        decoded with ``array.frombytes`` instead of parsed as JSON.
        """
        import array

        return array.array("f", vector).tobytes()

    @staticmethod
    def unpack(payload: bytes, dimension: int) -> list[float]:
        """The vector back from its packed form."""
        import array

        values = array.array("f")
        values.frombytes(payload)
        if len(values) != dimension:
            return []
        return list(values)
