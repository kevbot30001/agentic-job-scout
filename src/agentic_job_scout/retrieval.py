"""Rank postings by closeness to what you are looking for.

The same method as Research Radar: each *anchor* (your summary, each target or
secondary role, your résumé, jobs you liked) gives every posting a similarity,
z-scored per anchor so anchors on different scales are comparable. A posting's
score is its best anchor's z-score (secondary roles count a little less), plus
small boosts (watched company, keywords, freshness), minus a penalty when it
resembles jobs you marked not relevant.

Embeddings are cached by (model, content hash): job boards are re-read in full
every run, and unchanged postings are never embedded twice. Without an
embedding model, a TF-IDF cosine is used and the report says so.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

import numpy as np

from .normalize import Posting
from .store import JobStore

EMBED_CHUNK = 256
ProgressFn = Callable[[int, int], Awaitable[None]]
QUERY_INSTRUCTION = (
    "Instruct: Given a description of the job someone is looking for, retrieve job postings "
    "that fit it\nQuery: "
)
ANCHOR_OFFSETS = {"secondary": -0.35, "resume": -0.2}
TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#\-]+")
STOPWORDS = frozenset(
    "a an and are as at be by for from in is it its of on or that the this to with our we you "
    "your will team role work job about who what experience".split()
)


class Embedder(Protocol):
    model_id: str

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass(frozen=True, slots=True)
class Anchor:
    kind: str  # summary | role | secondary | resume | liked | disliked
    label: str
    text: str

    @property
    def is_query(self) -> bool:
        return self.kind in {"summary", "role", "secondary"}

    @property
    def is_negative(self) -> bool:
        return self.kind == "disliked"


@dataclass(frozen=True, slots=True)
class Ranked:
    posting: Posting
    job_id: str
    score: float
    matched: str | None
    matched_kind: str | None
    keyword_hits: tuple[str, ...] = ()
    watched: bool = False


@dataclass(slots=True)
class Ranking:
    ranked: list[Ranked]
    method: str
    note: str | None = None
    embedded_now: int = 0


def keyword_hits(posting: Posting, keywords: list[str]) -> tuple[str, ...]:
    haystack = f"{posting.title}\n{posting.description}".lower()
    return tuple(
        k
        for k in keywords
        if re.search(r"(?<![a-z0-9])" + re.escape(k.lower()) + r"(?![a-z0-9])", haystack)
    )


def _unit(matrix: np.ndarray) -> np.ndarray:
    lengths = np.linalg.norm(matrix, axis=1, keepdims=True)
    lengths[lengths == 0] = 1.0
    return matrix / lengths


def _zscores(matrix: np.ndarray) -> np.ndarray:
    if matrix.shape[1] < 2:
        return np.zeros_like(matrix)
    mean = matrix.mean(axis=1, keepdims=True)
    spread = matrix.std(axis=1, keepdims=True)
    spread[spread == 0] = 1.0
    return (matrix - mean) / spread


def _tokens(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOPWORDS and len(t) > 1]


def tfidf_similarities(anchors: list[Anchor], postings: list[Posting]) -> np.ndarray:
    documents = [_tokens(a.text) for a in anchors] + [_tokens(p.embedding_text()) for p in postings]
    df: Counter[str] = Counter()
    for tokens in documents:
        df.update(set(tokens))
    total = len(documents)
    idf = {t: math.log((total + 1) / (c + 1)) + 1 for t, c in df.items()}

    def vector(tokens: list[str]) -> dict[str, float]:
        counts = Counter(tokens)
        raw = {t: (1 + math.log(c)) * idf[t] for t, c in counts.items()}
        length = math.sqrt(sum(v * v for v in raw.values())) or 1.0
        return {t: v / length for t, v in raw.items()}

    anchor_vectors = [vector(tokens) for tokens in documents[: len(anchors)]]
    posting_vectors = [vector(tokens) for tokens in documents[len(anchors) :]]
    return np.array(
        [
            [sum(w * pv.get(t, 0.0) for t, w in av.items()) for pv in posting_vectors]
            for av in anchor_vectors
        ],
        dtype=np.float64,
    ).reshape(len(anchors), len(postings))


async def embedding_similarities(
    anchors: list[Anchor],
    postings: list[Posting],
    embedder: Embedder,
    store: JobStore,
    on_progress: ProgressFn | None = None,
) -> tuple[np.ndarray, int]:
    instruct = "qwen" in embedder.model_id.lower()
    anchor_texts = [
        (QUERY_INSTRUCTION + a.text) if (a.is_query and instruct) else a.text for a in anchors
    ]
    anchor_matrix = _unit(np.asarray(await embedder.embed(anchor_texts), dtype=np.float32))
    hashes = list(dict.fromkeys(p.content_hash for p in postings))
    cached = await store.embeddings(embedder.model_id, hashes)
    missing = [h for h in hashes if h not in cached]
    by_hash = {p.content_hash: p for p in postings}
    done = len(hashes) - len(missing)
    for start in range(0, len(missing), EMBED_CHUNK):
        chunk = missing[start : start + EMBED_CHUNK]
        vectors = await embedder.embed([by_hash[h].embedding_text() for h in chunk])
        fresh = {h: np.asarray(v, dtype=np.float32) for h, v in zip(chunk, vectors, strict=True)}
        await store.save_embeddings(embedder.model_id, fresh)
        cached.update(fresh)
        done += len(chunk)
        if on_progress is not None:
            await on_progress(done, len(hashes))
    matrix = _unit(np.stack([cached[p.content_hash] for p in postings]).astype(np.float32))
    return (anchor_matrix @ matrix.T).astype(np.float64), len(missing)


async def rank_postings(
    postings: list[tuple[Posting, str]],
    anchors: list[Anchor],
    *,
    store: JobStore,
    embedder: Embedder | None,
    keywords: list[str],
    watched: set[str],
    now: datetime,
    on_progress: ProgressFn | None = None,
) -> Ranking:
    if not postings:
        return Ranking(ranked=[], method="none")
    items = [posting for posting, _ in postings]
    if not anchors:
        anchors = [Anchor("summary", "your profile", " ".join(keywords) or "software engineer")]
    method, note, embedded = "embeddings", None, 0
    similarities: np.ndarray | None = None
    if embedder is not None:
        try:
            similarities, embedded = await embedding_similarities(
                anchors, items, embedder, store, on_progress
            )
            method = f"embeddings ({embedder.model_id})"
        except Exception as exc:  # noqa: BLE001 - any embedding failure degrades to lexical
            note = (
                f"Semantic ranking was unavailable ({str(exc)[:120]}); postings were ranked "
                "by word overlap instead."
            )
    if similarities is None:
        similarities = tfidf_similarities(anchors, items)
        method = "word overlap (TF-IDF)"
        if embedder is None and note is None:
            note = "No embedding model is configured; postings were ranked by word overlap."

    z = _zscores(similarities)
    z += np.array([[ANCHOR_OFFSETS.get(a.kind, 0.0)] for a in anchors])
    positive = [i for i, a in enumerate(anchors) if not a.is_negative]
    negative = [i for i, a in enumerate(anchors) if a.is_negative]
    best_rows = z[positive].argmax(axis=0) if positive else np.zeros(len(items), dtype=int)
    best = z[positive].max(axis=0) if positive else np.zeros(len(items))
    worst = z[negative].max(axis=0) if negative else None
    fresh_after = now - timedelta(days=7)
    ranked: list[Ranked] = []
    for index, (posting, job_id) in enumerate(postings):
        hits = keyword_hits(posting, keywords)
        title_hit = any(k.lower() in posting.title.lower() for k in hits)
        score = float(best[index]) + (0.5 if title_hit else 0.2 if hits else 0.0)
        is_watched = posting.company_key in watched
        if is_watched:
            score += 0.4
        if posting.posted_at and posting.posted_at >= fresh_after:
            score += 0.15
        if worst is not None and worst[index] > best[index]:
            score -= 0.5 * float(worst[index] - best[index])
        anchor = anchors[positive[int(best_rows[index])]] if positive else None
        ranked.append(
            Ranked(
                posting=posting,
                job_id=job_id,
                score=round(score, 4),
                matched=anchor.label if anchor else None,
                matched_kind=anchor.kind if anchor else None,
                keyword_hits=hits,
                watched=is_watched,
            )
        )
    ranked.sort(key=lambda r: (-r.score, r.job_id))
    return Ranking(ranked=ranked, method=method, note=note, embedded_now=embedded)
