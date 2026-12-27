"""Text embedders. All return L2-normalised float32 vectors, so dot product == cosine.

- MiniLMEmbedder: the real one (sentence-transformers/all-MiniLM-L6-v2, 384 dims, CPU-friendly).
  Downloads the model from Hugging Face on first use (~90 MB).
- HashEmbedder: offline, deterministic stand-in so tests and CI run without a model download.
  It hashes words and word-bigrams into buckets. It is lexical, NOT semantic, so never quote
  numbers produced with it.
"""
from __future__ import annotations

import re
import zlib
from functools import lru_cache

import numpy as np

from oncall.config import EMBED_DIMS, EMBEDDER, MINILM_MODEL

_TOKEN = re.compile(r"[a-z0-9_]+")


class HashEmbedder:
    name = "hash"
    dims = EMBED_DIMS

    def encode(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), self.dims), dtype=np.float32)
        for i, t in enumerate(texts):
            toks = _TOKEN.findall(t.lower())
            feats = toks + [a + " " + b for a, b in zip(toks, toks[1:])]
            for f in feats:
                h = zlib.crc32(f.encode())
                out[i, h % self.dims] += 1.0 if (h >> 16) & 1 else -1.0
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.maximum(norms, 1e-9)


class MiniLMEmbedder:
    name = "minilm"
    dims = EMBED_DIMS

    def __init__(self):
        try:
            from sentence_transformers import SentenceTransformer  # heavy import, only when needed
        except ImportError as e:
            raise SystemExit("sentence-transformers is not installed. Run `pip install -e .[dev]`, "
                             "or set ONCALL_EMBEDDER=hash for an offline (non-semantic) test run.") from e
        self.model = SentenceTransformer(MINILM_MODEL)

    def encode(self, texts: list[str]) -> np.ndarray:
        return self.model.encode(texts, batch_size=64, normalize_embeddings=True,
                                 convert_to_numpy=True, show_progress_bar=len(texts) > 500).astype(np.float32)


@lru_cache(maxsize=2)
def get_embedder(name: str = EMBEDDER):
    if name == "hash":
        return HashEmbedder()
    if name == "minilm":
        return MiniLMEmbedder()
    raise ValueError(f"unknown embedder {name!r}")
