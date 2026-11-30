"""One worker per lane on the same local database filesystem (Linux VPS)."""
import fcntl
from pathlib import Path

def acquire(root, lane):
    path = Path(root)
    path.mkdir(parents=True, exist_ok=True)
    handle = (path / (lane + ".lock")).open("a")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        raise RuntimeError("Another OmniVoice " + lane + " is running")
    return handle
