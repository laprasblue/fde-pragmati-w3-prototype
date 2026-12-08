"""Deterministic 64-dim hashing embedding (mock for the embedding API).

Good enough to rank chunks by shared skills; the point of the prototype is that RLS
filters rows BEFORE the cosine scan, which works the same with real 1,536-dim vectors.
"""
import hashlib
import math
import re

DIM = 64


def embed(text: str) -> str:
    v = [0.0] * DIM
    for tok in re.findall(r"[a-z0-9+#]+", text.lower()):
        h = int(hashlib.md5(tok.encode()).hexdigest(), 16)
        v[h % DIM] += 1.0 if (h >> 8) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return "[" + ",".join(f"{x / n:.5f}" for x in v) + "]"
