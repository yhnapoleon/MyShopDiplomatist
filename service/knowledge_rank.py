"""Scoped lexical and dense ranks with independently inspectable reciprocal-rank fusion."""
import atexit
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import unicodedata
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

from .knowledge_encoder import DIMENSION, MODEL_ID, MODEL_REVISION

ROOT = Path(__file__).resolve().parents[1]
INDEX_VERSION = f"bge-m3@{MODEL_REVISION}/cls512-l2-f32/jieba0.42.1-7197c3211ddd/bm25s0.3.16/lex2"
_worker = None
_lock = threading.Lock()
_vectors = OrderedDict()
# hyphenated model names, interface types and decimals are separate exact terms.
_identifier = re.compile(r"[a-z0-9]+(?:[-+.][a-z0-9]+)+", re.I)
_noise = set("的 了 吗 呢 啊 吧 有 我 你 是 这 那 和 在 请 想 能 可以 这个 那个 一下 怎么".split())
_aliases = {"apparel": {"中码": "m", "大码": "l", "洗标": "洗护"},
            "electronics": {"type-c": "usb-c", "typec": "usb-c"}}


class EncoderUnavailable(RuntimeError):
    pass


def _close():
    global _worker
    if _worker is not None:
        _worker.stdin.close()
        try:
            _worker.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _worker.kill()
            _worker.wait()
        _worker.stdout.close()
        _worker = None


def close_encoder():
    with _lock:
        _close()


atexit.register(close_encoder)


def _embed_batch(texts):
    global _worker
    if _worker is None or _worker.poll() is not None:
        _close()
        interpreter = os.environ.get("SERVICE_EMBEDDING_PYTHON") or (
            sys.executable if importlib.util.find_spec("torch") else sys._base_executable)
        model = os.environ.get("SERVICE_BGE_MODEL_DIR") or ROOT / ".local/models/bge-m3"
        _worker = subprocess.Popen(
            [interpreter, "-I", "-X", "utf8", str(ROOT / "service/knowledge_encoder.py"), str(model)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    try:
        _worker.stdin.write(json.dumps(texts, ensure_ascii=False) + "\n")
        _worker.stdin.flush()
        reply = _worker.stdout.readline()
        if not reply:
            raise EncoderUnavailable("本地 BGE-M3 未返回编码，请检查编码进程、权重及依赖")
        vectors = json.loads(reply)
        if len(vectors) != len(texts) or any(len(v) != DIMENSION for v in vectors):
            raise EncoderUnavailable("本地 BGE-M3 输出维度不符")
        return vectors
    except (BrokenPipeError, OSError, ValueError) as exc:
        raise EncoderUnavailable("本地 BGE-M3 编码进程不可用") from exc


def encode(texts: list[str]) -> list[list[float]]:
    """Encode new content with the pinned model. Cache only vectors keyed by content hash."""
    keys = [hashlib.sha256(s.encode("utf-8")).digest() for s in texts]
    with _lock:
        new = {key: s for key, s in zip(keys, texts) if key not in _vectors}
        if new:
            try:
                for key, vector in zip(new, _embed_batch(list(new.values())), strict=True):
                    _vectors[key] = vector
            except OSError as exc:
                raise EncoderUnavailable("找不到本地 BGE-M3 编码环境") from exc
        result = [_vectors[key] for key in keys]
        for key in keys:
            _vectors.move_to_end(key)
        while len(_vectors) > 128:
            _vectors.popitem(last=False)
        return result


@lru_cache(maxsize=2048)
def tokens(text, merchant):
    import jieba

    source = unicodedata.normalize("NFKC", text).casefold()
    words = [w for w in jieba.lcut(source, HMM=False) if w not in _noise and any(c.isalnum() for c in w)]
    words.extend(_identifier.findall(source))
    for alias, term in _aliases.get(merchant, {}).items():
        if alias in source:
            words.append(term)
    return words


def prewarm():
    import bm25s  # load scoring and scipy before accepting HTTP requests
    import jieba
    jieba.setLogLevel(30)
    tokens("商品资料", "")
    encode(["商品资料"])


@lru_cache(maxsize=32)
def _lexicon(merchant, documents):
    import bm25s
    bm = bm25s.BM25()
    bm.index([tokens(doc, merchant) for doc in documents], show_progress=False)
    return bm


def rank(merchant, question, rows):
    """Both channel cutoffs are applied after SQL has selected eligible segments."""
    import numpy as np

    rows = list({r["segment_id"]: r for r in rows}.values())
    if any(r["index_version"] != INDEX_VERSION for r in rows):
        raise EncoderUnavailable("资料索引与当前模型或分词代次不符")
    from .knowledge_import import index_text
    corpus = tuple(r["title"] + " " + index_text(r) for r in rows)
    bm = _lexicon(merchant, corpus)
    query_tokens = tokens(question, merchant)
    matched = [t for t in query_tokens if t in bm.vocab_dict]
    sparse = bm.get_scores(matched) if matched else np.zeros(len(rows))
    matrix = np.asarray([r["embedding"] for r in rows], dtype=np.float32)
    if matrix.shape != (len(rows), DIMENSION) or not np.isfinite(matrix).all():
        raise EncoderUnavailable("发布资料向量缺失或无效")
    query_vector = np.asarray(encode([question])[0], dtype=np.float32)
    dense = matrix @ query_vector

    def channel(scores, positive_only):
        order = sorted(range(len(rows)), key=lambda i: (-scores[i], rows[i]["segment_id"]))
        return [{"segment_id": str(rows[i]["segment_id"]), "score": round(float(scores[i]), 7)}
                for i in order if not positive_only or scores[i] > 0][:10]

    lexical, semantic = channel(sparse, True), channel(dense, False)
    fused = {}
    for route in (lexical, semantic):
        for position, item in enumerate(route, 1):
            key = item["segment_id"]
            fused[key] = fused.get(key, 0.0) + 1 / (60 + position)
    top = sorted(fused, key=lambda key: (-fused[key], key))[:5]
    return {"tokens": query_tokens, "bm25": lexical, "dense": semantic, "rrf_k": 60,
            "fused": [{"segment_id": key, "score": round(fused[key], 9)} for key in top]}

