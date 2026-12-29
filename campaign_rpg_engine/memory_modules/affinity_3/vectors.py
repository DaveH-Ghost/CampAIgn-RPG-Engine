"""Affinity 3 memory search: small meaning vectors for filed memories (spec Step 7).

Each active memory gets one vector from the embedding model of the active
provider (``*_EMBED_MODEL``, see :func:`campaign_rpg_engine.llm.client.get_embeddings`).
To keep saves small (the "tiny cartridge" rule) only the first
:data:`VECTOR_DIMS` numbers are kept, scaled to whole numbers -127..127: 256
bytes per memory. Tested Dec 2026: same top-3 recall as the full 4,096 floats.

Vectors belong to the model that made them; when the model changes they are
dropped and rebuilt on the next writer run. With no embedding model (or the
call failing) nothing here is used and memory works as before.
"""

from __future__ import annotations

import base64
import math
from array import array
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

VECTOR_DIMS = 256
"""Numbers kept per vector (the model is trained so the first ones carry most meaning)."""

Embedder = Callable[[list[str]], "tuple[str, list[list[float]]] | None"]
"""``embedder(texts) -> (model, vectors)``, or None when there's no embedding model."""


def call_embedder(texts: list[str]) -> tuple[str, list[list[float]]] | None:
    """Vectors for *texts* from the active provider's embedding model, or None."""
    from campaign_rpg_engine.llm.client import get_embeddings, resolve_embed_model

    model = resolve_embed_model()
    if model is None:
        return None
    vectors = get_embeddings(texts)
    if vectors is None:
        return None
    return model, vectors


def pack(vector: Iterable[float]) -> bytes:
    """First :data:`VECTOR_DIMS` numbers, scaled to -127..127, as bytes
    (padded with zeros for a model with shorter vectors)."""
    values = list(vector)[:VECTOR_DIMS]
    values += [0.0] * (VECTOR_DIMS - len(values))
    top = max((abs(v) for v in values), default=0.0) or 1.0
    return array("b", (max(-127, min(127, round(v / top * 127))) for v in values)).tobytes()


def similarity(a: bytes, b: bytes) -> float:
    """Cosine similarity of two packed vectors (1 = same meaning)."""
    va, vb = array("b", a), array("b", b)
    dot = sum(x * y for x, y in zip(va, vb))
    na = math.sqrt(sum(x * x for x in va))
    nb = math.sqrt(sum(y * y for y in vb))
    return dot / (na * nb) if na and nb else 0.0


@dataclass
class MemoryIndex:
    """Packed vectors by memory id, for one embedding model."""

    model: str = ""
    vectors: dict[str, bytes] = field(default_factory=dict)

    def __len__(self) -> int:
        return len(self.vectors)

    def has(self, memory_id: str) -> bool:
        return memory_id in self.vectors

    def use_model(self, model: str) -> None:
        """Vectors from another model can't be compared: drop them."""
        if model != self.model:
            self.model = model
            self.vectors = {}

    def add(self, memory_id: str, vector: Iterable[float]) -> None:
        self.vectors[memory_id] = pack(vector)

    def search(
        self,
        queries: list[bytes],
        candidates: Iterable[str],
        *,
        limit: int,
        min_similarity: float,
        within_best: float,
    ) -> list[tuple[str, float]]:
        """Best *limit* candidates by their closest query.

        Kept only if at least *min_similarity* and within *within_best* of the
        top hit (similarity alone doesn't separate right from wrong well; rank
        does). Best first.
        """
        if not queries:
            return []
        scored: list[tuple[float, str]] = []
        for memory_id in candidates:
            packed = self.vectors.get(memory_id)
            if packed is None:
                continue
            scored.append((max(similarity(q, packed) for q in queries), memory_id))
        if not scored:
            return []
        scored.sort(key=lambda sm: (-sm[0], sm[1]))
        best = scored[0][0]
        floor = max(min_similarity, best - within_best)
        return [(mid, sim) for sim, mid in scored[:limit] if sim >= floor]

    def export_state(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "dims": VECTOR_DIMS,
            "vectors": {
                mid: base64.b64encode(v).decode("ascii") for mid, v in sorted(self.vectors.items())
            },
        }

    @classmethod
    def from_state(cls, data: dict[str, Any] | None) -> MemoryIndex:
        if not data or int(data.get("dims") or 0) != VECTOR_DIMS:
            return cls()
        vectors: dict[str, bytes] = {}
        for mid, text in (data.get("vectors") or {}).items():
            try:
                packed = base64.b64decode(str(text), validate=True)
            except ValueError:
                continue
            if len(packed) == VECTOR_DIMS:
                vectors[str(mid)] = packed
        return cls(model=str(data.get("model") or ""), vectors=vectors)
