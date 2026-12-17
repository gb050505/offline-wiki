"""Meaning-based search over the book passages with a small local embedding model (qwen3-embedding:0.6b).

Vectors for every passage are stored in search\\vectors.npy (float16) with their passage ids in
search\\vector_ids.npy. build() embeds only passages that are new since the last build, so adding a book
costs seconds. At question time one short embedding call is made and the cosine search takes milliseconds.

Usage:  python embeddings.py          (embed new passages)
"""
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.request

import numpy as np

from common import DB_PATH, OLLAMA_URL, SEARCH_DIR

EMBED_MODEL = "qwen3-embedding:0.6b"
VECTORS = os.path.join(SEARCH_DIR, "vectors.npy")
IDS = os.path.join(SEARCH_DIR, "vector_ids.npy")
TOP_K = 30
BATCH = 32
# The model was trained to embed questions with an instruction and passages without one.
QUERY_PREFIX = "Instruct: Given a survival, first aid or emergency question, retrieve passages that answer it\nQuery: "

_cache = {"mtime": None, "vectors": None, "ids": None}
_lock = threading.Lock()


def _embed(texts, num_ctx=1024):
    req = urllib.request.Request(f"{OLLAMA_URL}/api/embed", headers={"Content-Type": "application/json"},
                                 data=json.dumps({"model": EMBED_MODEL, "input": texts, "truncate": True,
                                                  "keep_alive": "30m", "options": {"num_ctx": num_ctx}}).encode())
    with urllib.request.urlopen(req, timeout=300) as r:
        vecs = np.asarray(json.loads(r.read())["embeddings"], dtype=np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-9
    return vecs


def _load():
    """Load the vectors once, and again only when the files change (after new books are embedded)."""
    if not (os.path.exists(VECTORS) and os.path.exists(IDS)):
        return None, None
    mtime = os.path.getmtime(VECTORS)
    with _lock:
        if _cache["mtime"] != mtime:
            _cache.update(mtime=mtime, vectors=np.load(VECTORS).astype(np.float32), ids=np.load(IDS))
        return _cache["vectors"], _cache["ids"]


def vector_search(question, k=TOP_K):
    vectors, ids = _load()
    if vectors is None or not len(ids):
        return []
    q = _embed([QUERY_PREFIX + question], num_ctx=512)[0]
    scores = vectors @ q
    top = np.argpartition(-scores, min(k, len(scores) - 1))[:k]
    return [int(ids[i]) for i in top[np.argsort(-scores[top])]]


def build(progress=print):
    """Embed passages that have no vector yet and drop vectors of passages that no longer exist."""
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=30)
    rows = con.execute("""SELECT c.rowid, c.title, c.heading, c.text FROM chunks c JOIN docs d ON d.id = c.doc_id
                          WHERE d.dup_of IS NULL""").fetchall()
    con.close()
    live = {r[0] for r in rows}
    removed = False
    if os.path.exists(VECTORS) and os.path.exists(IDS):
        vectors, ids = np.load(VECTORS), np.load(IDS)
        keep = np.isin(ids, list(live))
        removed = not keep.all()
        vectors, ids = vectors[keep], ids[keep]
    else:
        vectors, ids = np.zeros((0, 0), dtype=np.float16), np.zeros(0, dtype=np.int64)
    have = set(ids.tolist())
    todo = [r for r in rows if r[0] not in have]
    if not todo:
        if removed:
            _save(vectors, ids)
        return 0
    new_vecs, new_ids, t = [], [], time.time()
    for i in range(0, len(todo), BATCH):
        batch = todo[i:i + BATCH]
        # Title and section heading travel with the text, so the vector knows what the passage is about.
        texts = [f"{title} | {heading}\n{text}" if heading else f"{title}\n{text}" for _, title, heading, text in batch]
        new_vecs.append(_embed(texts).astype(np.float16))
        new_ids.extend(r[0] for r in batch)
        if progress and (i // BATCH) % 50 == 0:
            progress(f"embedded {i + len(batch)} of {len(todo)} passages ({time.time() - t:.0f} s)")
    added = np.vstack(new_vecs)
    vectors = added if vectors.size == 0 else np.vstack([vectors, added])
    ids = np.concatenate([ids, np.asarray(new_ids, dtype=np.int64)])
    _save(vectors, ids)
    return len(todo)


def _save(vectors, ids):
    for path, arr in ((VECTORS, vectors), (IDS, ids)):
        tmp = path + ".tmp.npy"
        np.save(tmp, arr)
        os.replace(tmp, path)


if __name__ == "__main__":
    n = build()
    print(f"Embedded {n} new passages.")
    sys.exit(0)
