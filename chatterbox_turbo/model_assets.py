"""Download the complete pinned public Turbo snapshot at build time, then verify locally."""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path("/opt/models/chatterbox-turbo")
REVISION = "1e4698ca7cbb41ff030c4185f0927a3b42d76924"
REPO = "ResembleAI/chatterbox-turbo"
MANIFEST = ROOT / "embedded-model-manifest.json"
REQUIRED = {"ve.safetensors", "t3_turbo_v1.safetensors", "s3gen.safetensors",
            "s3gen_meanflow.safetensors", "conds.pt", "vocab.json", "merges.txt",
            "added_tokens.json", "special_tokens_map.json", "tokenizer_config.json",
            "t3_turbo_v1.yaml", "README.md"}

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def fetch():
    from huggingface_hub import snapshot_download
    ROOT.mkdir(parents=True, exist_ok=True)
    snapshot_download(repo_id=REPO, revision=REVISION, local_dir=str(ROOT),
                      allow_patterns=sorted(REQUIRED), max_workers=3)
    files = {}
    for name in sorted(REQUIRED):
        p = ROOT / name
        if not p.is_file() or p.stat().st_size == 0:
            raise RuntimeError(f"Missing model asset: {name}")
        files[name] = {"bytes": p.stat().st_size, "sha256": digest(p)}
    MANIFEST.write_text(json.dumps({"repo": REPO, "revision": REVISION,
                                   "files": files}, indent=2) + "\n")
    verify()

def verify():
    manifest = json.loads(MANIFEST.read_text())
    if manifest["repo"] != REPO or manifest["revision"] != REVISION or set(manifest["files"]) != REQUIRED:
        raise RuntimeError("Model manifest mismatch")
    for name, expected in manifest["files"].items():
        p = ROOT / name
        if not p.is_file() or p.stat().st_size != expected["bytes"] or digest(p) != expected["sha256"]:
            raise RuntimeError(f"Model asset verification failed: {name}")
    print("PASS: complete pinned Turbo model; bytes=", sum(x["bytes"] for x in manifest["files"].values()))

if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        fetch()
    elif sys.argv[1:] == ["verify"]:
        verify()
    else:
        raise SystemExit("use fetch or verify")
