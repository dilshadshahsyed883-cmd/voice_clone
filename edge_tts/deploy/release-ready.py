"""Offline source gate and stopped-service schema/queue compatibility check."""
import argparse, sqlite3, subprocess, sys
from pathlib import Path

def offline(root,mode='anonymous'):
    root=Path(root)
    if root.is_symlink() or root.resolve()!=root or not root.is_dir():
        raise SystemExit("Unsafe data root")
    path=root/"jobs.sqlite3"
    if not path.exists(): raise SystemExit("Existing release database missing")
    if path.is_symlink() or not path.is_file(): raise SystemExit("Unsafe database")
    with sqlite3.connect(path.as_uri()+"?mode=ro",uri=True) as db:
        version=db.execute("PRAGMA user_version").fetchone()[0]
        allowed=(1,2,7) if mode=="registered" else (1,2)
        if version not in allowed: raise SystemExit("Unsupported schema; review migration")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None: raise SystemExit("Database foreign key integrity failed")
        if db.execute("PRAGMA quick_check").fetchone()[0]!="ok": raise SystemExit("Database integrity failed")
        if db.execute("SELECT count(*) FROM jobs WHERE deleted=0 AND status IN ('queued','processing')").fetchone()[0]:
            raise SystemExit("Drain Edge jobs first")
    print("OFFLINE_STATE=PASS")

def source():
    package=Path(__file__).resolve().parents[1]
    # Executed with release-specific Python, disposable test state only.
    subprocess.run([sys.executable,"-m","unittest","discover","-s",str(package/"tests"),"-v"],check=True)
    print("BACKEND_SOURCE_GATE=PASS")

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    group=parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--source",action="store_true")
    group.add_argument("--offline-state")
    parser.add_argument("--account-mode",choices=("anonymous","registered"),default="anonymous")
    args=parser.parse_args()
    source() if args.source else offline(args.offline_state,args.account_mode)
