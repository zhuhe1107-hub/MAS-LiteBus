from __future__ import annotations

import collections
import hashlib
import math
import re
from dataclasses import dataclass, field
from typing import Iterable

from mas_litebus.runtime.protocol import new_id, now_ts


TOKEN_RE = re.compile(r"[A-Za-z0-9_+.-]+|[\u4e00-\u9fff]")

# Small static stop list (EN + ZH function words). Used as a cheap IDF
# approximation: high-frequency, low-information tokens contribute less so a
# pair of documents is not pulled together merely by shared connective words.
STOPWORDS = frozenset(
    {
        "the", "a", "an", "of", "to", "and", "or", "in", "on", "for", "with",
        "is", "are", "be", "by", "as", "at", "it", "this", "that",
        "\u7684", "\u4e86", "\u548c", "\u4e0e", "\u5728", "\u662f", "\u5e76", "\u53ca", "\u5bf9", "\u628a", "\u4e5f", "\u8fd8",
        "\u8fd9", "\u90a3", "\u4e00\u4e2a", "\u8fdb\u884c", "\u4ee5\u53ca", "\u53ef\u4ee5", "\u9700\u8981", "\u901a\u8fc7",
    }
)


def _strip_punct(token: str) -> str:
    # Drop leading/trailing dots so "world" and "world." map to the same token
    # while internal punctuation in identifiers ("3.9", "af_unix") is preserved.
    return token.strip(".")


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for raw in TOKEN_RE.findall(text.lower()):
        tok = _strip_punct(raw)
        if tok:
            out.append(tok)
    return out


def _is_cjk(token: str) -> bool:
    return len(token) == 1 and "\u4e00" <= token <= "\u9fff"


class HashEmbedding:
    """Deterministic, dependency-free semantic sketch.

    A non-text vector representation that avoids any external model download
    while being more than a single-hash bag of words. Each input is encoded as
    a signed **count-sketch** with three feature families:

    1. Whole-token features hashed into ``word_buckets`` independent buckets
       (multi-hash count-sketch). Spreading every token over k>1 buckets makes
       two unrelated tokens far less likely to become identical vectors than
       the single-bucket scheme, where any (bucket, sign) collision produced
       cosine == 1.0.
    2. Latin char-trigram features (``#run#`` -> ``#ru``/``run``/``un#``) so
       morphological variants ("run"/"running") and near-spellings share
       signal \u2014 genuine sub-word robustness with no tokenizer model.
    3. Adjacent-CJK bigram features so Chinese phrases ("\u90e8\u7f72"/"\u811a\u672c") carry
       sub-word meaning the single-character scheme could not express.

    Term frequency is weighted sub-linearly (1 + log(tf)) and a small static
    stop list down-weights function words (a cheap IDF surrogate). The result
    is L2-normalized so cosine similarity is well defined.
    """

    TRIGRAM_WEIGHT = 0.5
    BIGRAM_WEIGHT = 0.7
    STOPWORD_WEIGHT = 0.25

    def __init__(self, dim: int = 128, word_buckets: int = 2, use_subword: bool = True) -> None:
        self.dim = dim
        self.word_buckets = max(1, word_buckets)
        self.use_subword = use_subword

    def _scatter(self, vec: list[float], key: str, weight: float, k: int) -> None:
        # One blake2b digest provides k disjoint 5-byte slices (4 bytes pick the
        # bucket, 1 byte the sign), i.e. k independent hash functions.
        digest = hashlib.blake2b(key.encode("utf-8"), digest_size=max(8, 5 * k)).digest()
        for j in range(k):
            base = j * 5
            bucket = int.from_bytes(digest[base : base + 4], "little") % self.dim
            sign = 1.0 if digest[base + 4] % 2 == 0 else -1.0
            vec[bucket] += sign * weight

    def encode(self, text: str) -> list[float]:
        tokens = tokenize(text)
        counts = collections.Counter(tokens)
        vec = [0.0] * self.dim
        for token, tf in counts.items():
            weight = 1.0 + math.log(tf)
            if token in STOPWORDS:
                weight *= self.STOPWORD_WEIGHT
            self._scatter(vec, token, weight, self.word_buckets)
            if self.use_subword and token.isalnum() and token.isascii() and len(token) >= 3:
                padded = f"#{token}#"
                for i in range(len(padded) - 2):
                    self._scatter(vec, "t$" + padded[i : i + 3], weight * self.TRIGRAM_WEIGHT, 1)
        if self.use_subword:
            for first, second in zip(tokens, tokens[1:]):
                if _is_cjk(first) and _is_cjk(second):
                    self._scatter(vec, "b$" + first + second, self.BIGRAM_WEIGHT, 1)
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0:
            return vec
        return [v / norm for v in vec]


def cosine(a: Iterable[float], b: Iterable[float]) -> float:
    av = list(a)
    bv = list(b)
    if not av or not bv or len(av) != len(bv):
        return 0.0
    dot = sum(x * y for x, y in zip(av, bv))
    an = math.sqrt(sum(x * x for x in av))
    bn = math.sqrt(sum(y * y for y in bv))
    if an == 0 or bn == 0:
        return 0.0
    return dot / (an * bn)


@dataclass
class StateObject:
    state_id: str
    producer: str
    vector: list[float]
    source_summary: str
    task_id: str
    kind: str = "embedding"
    dtype: str = "float32"
    created_at: str = field(default_factory=now_ts)

    @property
    def dim(self) -> int:
        return len(self.vector)

    @property
    def size_bytes(self) -> int:
        return len(self.vector) * 4

    def metadata(self) -> dict[str, str | int]:
        return {
            "state_id": self.state_id,
            "producer": self.producer,
            "type": self.kind,
            "dim": self.dim,
            "dtype": self.dtype,
            "size_bytes": self.size_bytes,
            "created_at": self.created_at,
            "task_id": self.task_id,
        }


class StateStore:
    def __init__(self, embedder: HashEmbedding | None = None) -> None:
        self.embedder = embedder or HashEmbedding()
        self._states: dict[str, StateObject] = {}

    def create(self, text: str, producer: str, task_id: str) -> StateObject:
        state = StateObject(
            state_id=new_id("state"),
            producer=producer,
            vector=self.embedder.encode(text),
            source_summary=text[:240],
            task_id=task_id,
        )
        self._states[state.state_id] = state
        return state

    def put_vector(
        self, vector: list[float], producer: str, task_id: str, source_summary: str
    ) -> StateObject:
        state = StateObject(
            state_id=new_id("state"),
            producer=producer,
            vector=vector,
            source_summary=source_summary[:240],
            task_id=task_id,
        )
        self._states[state.state_id] = state
        return state

    def fetch(self, state_id: str) -> StateObject:
        return self._states[state_id]

    def all_states(self) -> list[StateObject]:
        return list(self._states.values())

