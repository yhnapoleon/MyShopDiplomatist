"""Rebuild the portable fixture embeddings: python -m service.knowledge_seed.build_vectors."""
import base64
import gzip
import hashlib
import json
import struct
from pathlib import Path

from ..knowledge_import import index_text, parse_document
from ..knowledge_rank import DIMENSION, INDEX_VERSION, encode


def main():
    here = Path(__file__).parent
    texts = {}
    for release in json.loads((here / "catalog.json").read_text(encoding="utf-8")):
        for doc in release["documents"]:
            rows, issues = parse_document((here / doc["file"]).read_bytes(), doc["filename"],
                                          doc["kind"], doc.get("metadata", {}))
            if issues:
                raise ValueError((doc["filename"],issues))
            for row in rows:
                text = index_text(row)
                texts[hashlib.sha256(text.encode()).hexdigest()] = text
    vectors = {key: base64.b64encode(struct.pack(f"<{DIMENSION}f", *vec)).decode()
               for key, vec in zip(texts, encode(list(texts.values())), strict=True)}
    out = here / "vectors.json.gz"
    out.write_bytes(gzip.compress(json.dumps(dict(index_version=INDEX_VERSION,vectors=vectors),
                                             separators=(",", ":")).encode(), mtime=0))
    print(f"{len(vectors)} BGE-M3 vectors, {DIMENSION} float32 per vector, {out.stat().st_size} bytes")


if __name__ == "__main__":
    main()
