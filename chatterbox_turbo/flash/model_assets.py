"""Download the complete pinned public Flash snapshot at build time, then verify locally."""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path("/opt/models/chatterbox-flash")
REVISION = "4385507288b8197e6dab8b4e6b1603328d549d9d"
REPO = "ResembleAI/chatterbox-flash"
MANIFEST = ROOT / "embedded-model-manifest.json"
REQUIRED = {"ve.safetensors", "t3_flash.safetensors", "s3gen.safetensors", "tokenizer.json"}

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
    print("PASS: complete pinned Flash model; bytes=", sum(x["bytes"] for x in manifest["files"].values()))

if __name__ == "__main__":
    if sys.argv[1:] == ["fetch"]:
        fetch()
    elif sys.argv[1:] == ["verify"]:
        verify()
    else:
        raise SystemExit("use fetch or verify")
