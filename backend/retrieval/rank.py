"""Deterministic local baselines and rank fusion shared with the cloud path."""

from __future__ import annotations

import math
import re
from collections import Counter
from zlib import crc32

from .index import DIM


def rrf(*rankings: list[str], k=60) -> list[str]:
    scores = Counter()
    for ids in rankings:
        for position, uid in enumerate(dict.fromkeys(ids), 1):
            scores[uid] += 1 / (k + position)
    return sorted(scores, key=lambda uid: (-scores[uid], uid))


def grams(text: str, n=2):
    return [
        token[i : i + n]
        for token in re.findall(r"\w+", text.lower())
        for i in range(len(token) - n + 1)
    ]


def local_vector(text: str) -> list[float]:
    # Signed feature hashing of Chinese unigrams/bigrams. No pretrained semantics.
    vector = [0.0] * DIM
    for n, weight in [(1, 0.5), (2, 1)]:
        for gram in grams(text, n):
            h = crc32(gram.encode())
            vector[h % DIM] += weight if h & (1 << 31) else -weight
    return vector


def cosine_search(query: list[float], vectors: dict, keys: list[str]) -> list[str]:
    norm = math.hypot(*query) or 1

    def score(k):
        v = vectors[k]
        return sum(a * b for a, b in zip(query, v, strict=True)) / (norm * (math.hypot(*v) or 1))

    return sorted(keys, key=lambda k: (-score(k), k))[:20]


def keyword_search(query: str, docs: dict) -> list[str]:
    # BM25 over the eligible documents, with bigrams and no external tokenizer.
    terms = set(grams(query))
    counts = {key: Counter(grams(d.text)) for key, d in docs.items()}
    n = len(docs)
    df = Counter(t for c in counts.values() for t in c if t in terms)
    avg_len = sum(c.total() for c in counts.values()) / n or 1
    scores = {}
    for key, c in counts.items():
        norm = 1.2 * (0.25 + 0.75 * c.total() / avg_len)
        scores[key] = sum(
            math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) * 2.2 * c[t] / (c[t] + norm)
            for t in sorted(terms & c.keys())
        )
    return sorted((k for k, value in scores.items() if value > 0), key=lambda k: (-scores[k], k))[
        :20
    ]


CONCEPTS = [
    (
        "安静",
        "内院",
        "清静",
        "远离主路",
        "不临街",
        "怕吵",
        "隔音",
        "双层窗",
        "不靠马路",
    ),
    ("采光", "向阳", "明亮", "日照", "光线好"),
    ("独卫", "独立卫生间", "独用卫浴"),
    ("靠近地铁", "地铁口", "地铁站", "近地铁"),
    ("养猫", "带猫", "猫咪"),
    ("合租", "分间", "单间"),
]


def local_rerank(query: str, passages: list[str]) -> list[tuple[int, float]]:
    concepts = [group for group in CONCEPTS if any(word in query for word in group)]
    avoid = re.findall(r"(?:不要|不想|不靠|避开|远离)([\u4e00-\u9fff]{2})", query)
    bigrams, trigrams = set(grams(query)), set(grams(query, 3))

    def score(text):
        value = len(bigrams & set(grams(text))) + 2 * len(trigrams & set(grams(text, 3)))
        value += 5 * sum(any(word in text for word in group) for group in concepts)
        value -= 6 * sum(word in text and f"远离{word}" not in text for word in avoid)
        return float(value)

    return sorted(enumerate(map(score, passages)), key=lambda pair: -pair[1])
