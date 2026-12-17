"""Lexical tokenizer shared by the index builder and the query path.

The tokenizer is the single place that decides what a "term" is.  The
index builder and the query planner must agree exactly: a term that the
builder never wrote cannot be found, and a term the builder wrote under a
different spelling silently disappears from the results.

Chinese is handled as character bigrams (plus unigrams for one-character
runs), which is the standard trick for lexical search over Chinese text
without shipping a segmentation dictionary.  Latin words are kept whole.
"""
from __future__ import annotations

import re

# Question filler that carries no retrieval signal. Content words are kept.
_STOP_BIGRAMS = {
    "什么", "哪些", "是否", "如何", "怎么", "为何", "为什么", "请问", "一下",
    "关于", "有没有", "多少", "何时", "谁负", "负责",  # 负责 alone is filler; 负责人 bigrams still match via 责人
    "会议", "纪要", "里面", "提到", "说过", "讨论", "内容",
}
_LATIN = re.compile(r"[a-z0-9][a-z0-9_\-]*")
_CJK_RUN = re.compile(r"[一-鿿]+")


def tokenize(text: str) -> list[str]:
    """Chinese bigrams (+unigrams for short runs) and latin word tokens."""
    lowered = (text or "").lower()
    tokens: list[str] = []
    for match in _LATIN.finditer(lowered):
        word = match.group(0)
        if len(word) >= 2:
            tokens.append(word)
    for run in _CJK_RUN.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
            continue
        for i in range(len(run) - 1):
            bigram = run[i : i + 2]
            if bigram not in _STOP_BIGRAMS:
                tokens.append(bigram)
    return tokens


__all__ = ["tokenize"]
