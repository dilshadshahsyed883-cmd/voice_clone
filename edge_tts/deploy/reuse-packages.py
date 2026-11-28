"""Copy verified installed modules into a fresh, independent Linux venv.

Only a successful current release is a source. Never copy executable entry
points (their shebangs may refer to the old release), share a mutable venv,
or run package code with deployment privileges.
"""
from pathlib import Path
import os
import shutil
import stat
import sys
import tempfile

class NotReusable(Exception):
    pass

def require(ok, message):
    if not ok:
        raise NotReusable(message)

def trusted(path, *, directory=False):
    st = path.lstat()
    require(stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode),
            "Unexpected package path type")
    require(st.st_uid == os.geteuid() and not st.st_mode & 0o022,
            "Package path is not deployment-owned and read-only to service")

def config(venv):
    path = venv / "pyvenv.cfg"
    trusted(path)
    return dict((k.strip().lower(), v.strip()) for k, v in
                (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line))

def reuse(old, new):
    old, new = Path(old), Path(new)
    require(old.is_absolute() and new.is_absolute() and old != new,
            "Separate absolute release paths required")
    for path in (old, new, old / "edge_tts", new / "edge_tts",
                 old / ".venv", new / ".venv"):
        trusted(path, directory=True)
        require(path.resolve() == path, "Symlink in release path")
    reqs = [p / "edge_tts" / "requirements.txt" for p in (old, new)]
    for path in reqs:
        trusted(path)
    require(reqs[0].read_bytes() == reqs[1].read_bytes(), "Requirements changed")
    version = ".".join(str(x) for x in sys.version_info[:3])
    rel = Path("lib") / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
    libraries = []
    for release in (old, new):
        venv = release / ".venv"
        cfg = config(venv)
        require(cfg.get("version") == version and
                cfg.get("include-system-site-packages", "").lower() == "false",
                "Python version or isolation changed")
        require((venv / "bin/python").resolve() == Path(sys.executable).resolve(),
                "Base Python interpreter changed")
        lib = venv / rel
        require(lib.resolve() == lib, "Symlink in module directory")
        for path in (lib.parent.parent, lib.parent, lib):
            trusted(path, directory=True)
        libraries.append(lib)
    source, dest = libraries
    # Reject symlinks, special files, writable packages and relocations that
    # would still reference a previous release. Do not import copied modules.
    for base, dirs, files in os.walk(source, followlinks=False):
        for name in dirs:
            trusted(Path(base) / name, directory=True)
        for name in files:
            path = Path(base) / name
            trusted(path)
            if name.endswith((".pth", ".egg-link")):
                require(str(old) not in path.read_text(errors="replace"),
                        "Package contains a previous-release path")
    # Fresh scripts and pyvenv.cfg stay in the candidate. Copying the whole
    # site-packages tree preserves metadata and binary extensions independently.
    with tempfile.TemporaryDirectory(prefix=".dependency-copy-", dir=dest.parent) as temp:
        candidate = Path(temp) / "site-packages"
        shutil.copytree(source, candidate)
        shutil.rmtree(dest)
        candidate.rename(dest)

if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: reuse-packages.py OLD_RELEASE NEW_RELEASE")
    try:
        reuse(sys.argv[1], sys.argv[2])
    except (NotReusable, OSError, ValueError) as exc:
        print("DEPENDENCY_REUSE_SKIPPED=" + str(exc))
        raise SystemExit(1)
