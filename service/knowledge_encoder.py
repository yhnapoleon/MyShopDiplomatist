"""Isolated, offline BGE-M3 CPU encoder. One JSON request/response per line."""
import hashlib
import json
import os
import sys
from pathlib import Path

MODEL_ID = "BAAI/bge-m3"
MODEL_REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
DIMENSION = 1024
MAX_LENGTH = 512
FILES = {
    "pytorch_model.bin": "b5e0ce3470abf5ef3831aa1bd5553b486803e83251590ab7ff35a117cf6aad38",
    "tokenizer.json": "21106b6d7dab2952c1d496fb21d5dc9db75c28ed361a05f5020bbba27810dd08",
    "tokenizer_config.json": "a62b2b6784f990259fddef5f16388693a8043be4f69179e6a5257eeb3f9abac4",
    "special_tokens_map.json": "8c785abebea9ae3257b61681b4e6fd8365ceafde980c21970d001e834cf10835",
    "sentencepiece.bpe.model": "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865",
    "config.json": "26159e7ad065073448460117eb24b7a4572f6f4e78eadff65dc0a11c052449fa",
}


def main():
    os.environ.update(HF_HUB_OFFLINE="1", USE_TF="0", USE_FLAX="0", TOKENIZERS_PARALLELISM="false")
    directory = Path(sys.argv[1])
    for filename, expected in FILES.items():
        with (directory / filename).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(f"{MODEL_ID} {filename} SHA-256 mismatch")

    import torch
    from transformers import AutoModel, AutoTokenizer

    torch.set_num_threads(max(1, min(4, os.cpu_count() or 1)))
    tokenizer = AutoTokenizer.from_pretrained(directory, local_files_only=True, use_fast=True)
    model = AutoModel.from_pretrained(directory, use_safetensors=False, local_files_only=True).eval()
    for line in sys.stdin:
        texts = json.loads(line)
        vectors = []
        with torch.inference_mode():
            for offset in range(0, len(texts), 8):
                inputs = tokenizer(texts[offset:offset + 8], padding=True, truncation=True,
                                   max_length=MAX_LENGTH, return_tensors="pt")
                cls = model(**inputs).last_hidden_state[:, 0]
                vectors.extend(torch.nn.functional.normalize(cls, dim=-1).tolist())
        print(json.dumps(vectors, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
