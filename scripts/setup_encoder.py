"""Fetch the exact six model files consumed by the offline knowledge encoder."""
import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from service.knowledge_encoder import FILES, MODEL_ID, MODEL_REVISION


def check(path, expected):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == expected


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=ROOT / ".local/models/bge-m3")
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    for filename, digest in FILES.items():
        path = args.directory / filename
        if not check(path, digest):
            if args.check_only:
                raise SystemExit(f"Missing file or SHA-256 mismatch: {path}")
            from huggingface_hub import hf_hub_download
            hf_hub_download(MODEL_ID, filename, revision=MODEL_REVISION, local_dir=args.directory)
            if not check(path, digest):
                raise SystemExit(f"SHA-256 mismatch after download: {path}")
        print("OK", filename)

