#!/usr/bin/env bash
# Manual VPS terminal only. No public ingress changes or other service control.
set -Eeuo pipefail
set +x
umask 077
fail(){ printf 'BLOCKED: %s\n' "$*" >&2; exit 1; }
[[ "$EUID" == 0 && "$#" == 2 ]] || fail 'sudo edge-tts-web-deploy <40-hex-main-SHA> bootstrap|preflight|stage'
SHA="$1"; MODE="$2"
[[ "$SHA" =~ ^[0-9a-f]{40}$ ]] || fail 'Exact SHA required'
[[ "$MODE" =~ ^(bootstrap|preflight|stage)$ ]] || fail 'Unknown mode'
REPO=https://github.com/dilshadshahsyed883-cmd/voice_clone.git
ROOT=/srv/edge-tts-web
DATA=/var/lib/edge-tts-web
CONF=/etc/edge-tts-web
BACKUPS=/var/backups/edge-tts-web
UNIT=/etc/systemd/system/edge-tts-web.service
HELPER=/usr/local/sbin/edge-tts-web-deploy
USER_NAME=edgettsweb
for c in git python3 tar systemctl nginx curl flock runuser install ss sha256sum; do
  command -v "$c" >/dev/null || fail "Missing prerequisite $c"
done
exec 8>/run/lock/edge-tts-web-release.lock
flock -n 8 || fail 'Edge TTS release/cutover already running'
nginx -t >/dev/null 2>&1 || fail 'Existing Nginx invalid'
export GIT_TERMINAL_PROMPT=0
remote_main(){ git ls-remote --exit-code "$REPO" refs/heads/main | awk '{print $1}'; }
[[ "$(remote_main)" == "$SHA" ]] || fail 'Approved SHA does not match remote main'
WORK="$(mktemp -d /root/edge-tts-release.XXXXXXXX)"
STAGE=''; OLD=''; PROMOTED=0; DONE=0; WAS_ACTIVE=0
cleanup(){
  local rc=$?
  trap - EXIT
  if (( PROMOTED == 1 && DONE == 0 )); then
    if [[ "${ACCOUNT_MODE:-anonymous}" == registered ]]; then
      systemctl stop edge-tts-web.service || true
      echo "REGISTERED_PROMOTION_FAILED_SERVICE_STOPPED; MANUAL_RECOVERY_REQUIRED" >&2
      echo "FAILED_CANDIDATE_RETAINED=$STAGE" >&2
      rm -rf -- "$WORK"
      exit "$rc"
    fi
    if [[ -n "$OLD" && -d "$OLD" ]]; then
      # Never automatically reopen a registered database with a previous release.
      # A registered failure requires manual compatible forward repair; preserve all data.
      if [[ -f "$DATA/jobs.sqlite3" ]] && python3 -c 'import sqlite3,sys; db=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); sys.exit(0 if db.execute("PRAGMA user_version").fetchone()[0]>=3 else 1)' "$DATA/jobs.sqlite3"; then
        systemctl stop edge-tts-web.service || true
        echo "REGISTERED_SCHEMA_ROLLBACK_BLOCKED_SERVICE_STOPPED" >&2
        rm -rf -- "$WORK"
        exit "$rc"
      fi
      # v2 private data must never be served by a pre-isolation binary.
      if [[ -f "$DATA/jobs.sqlite3" ]] && python3 -c 'import sqlite3,sys; db=sqlite3.connect("file:"+sys.argv[1]+"?mode=ro",uri=True); sys.exit(0 if db.execute("PRAGMA user_version").fetchone()[0]>=2 else 1)' "$DATA/jobs.sqlite3"; then
        if [[ ! -f "$OLD/edge_tts/sessions.py" ]]; then
          systemctl stop edge-tts-web.service || true
          echo 'PRIVATE_SCHEMA_ROLLBACK_BLOCKED_SERVICE_STOPPED' >&2
          rm -rf -- "$WORK"
          exit "$rc"
        fi
      fi
      if ln -s "$OLD" "$ROOT/.rollback-$SHA" && mv -Tf "$ROOT/.rollback-$SHA" "$ROOT/current"; then
        if (( WAS_ACTIVE == 1 )); then systemctl restart edge-tts-web.service || echo 'ROLLBACK_SERVICE_FAILED' >&2
        else systemctl stop edge-tts-web.service || echo 'ROLLBACK_STOP_FAILED' >&2; fi
      else echo 'ROLLBACK_LINK_FAILED' >&2; fi
    else
      systemctl stop edge-tts-web.service || echo 'ROLLBACK_STOP_FAILED' >&2
      rm -f "$ROOT/current"
    fi
    echo 'EDGE_TTS_ONLY_ROLLBACK_ATTEMPTED' >&2
  fi
  if [[ -n "$STAGE" && "$STAGE" == "$ROOT/releases/$SHA" && "$DONE" == 0 ]]; then
    # Keep failed candidate for inspection; no persistent state is removed.
    echo "FAILED_CANDIDATE_RETAINED=$STAGE" >&2
  fi
  rm -rf -- "$WORK"
  exit "$rc"
}
trap cleanup EXIT
git clone --quiet --depth 1 --branch main "$REPO" "$WORK/source"
[[ "$(git -C "$WORK/source" rev-parse HEAD)" == "$SHA" ]] || fail 'Clone SHA mismatch'
git -C "$WORK/source" ls-tree -r "$SHA" edge_tts/ > "$WORK/tree"
[[ -s "$WORK/tree" ]] || fail 'Web subtree missing'
if grep -Eq '^(120000|160000) ' "$WORK/tree"; then fail 'Symlink/submodule in web release'; fi
git -C "$WORK/source" archive --format=tar "$SHA:edge_tts" > "$WORK/web.tar"
DIGEST="$(sha256sum "$WORK/web.tar" | awk '{print $1}')"
mkdir "$WORK/web"
tar -xf "$WORK/web.tar" -C "$WORK/web" --no-same-owner
SRC="$WORK/web"
for f in run.py requirements.txt deploy/edge-tts-web.service deploy/edge-tts-web.env.example deploy/guarded-release.sh deploy/check-env.py deploy/nginx-cutover.sh deploy/release-ready.py deploy/reuse-packages.py deploy/verify-ci.py; do
  [[ -f "$SRC/$f" ]] || fail "Missing release file $f"
done
bash -n "$SRC/deploy/guarded-release.sh"
bash -n "$SRC/deploy/nginx-cutover.sh"
safe_dir(){
  local p="$1" owner="$2" mode="$3"
  if [[ -e "$p" || -L "$p" ]]; then
    [[ -d "$p" && ! -L "$p" && "$(stat -c '%U:%a' "$p")" == "$owner:$mode" ]] || fail "Unsafe directory $p"
  else
    install -d -o "$owner" -g "$(id -gn "$owner")" -m "$mode" "$p"
  fi
}
if [[ "$MODE" == bootstrap ]]; then
  if ! id "$USER_NAME" >/dev/null 2>&1; then
    useradd --system --user-group --home-dir "$DATA" --shell /usr/sbin/nologin "$USER_NAME"
  fi
  [[ "$(id -u "$USER_NAME")" != 0 && "$(getent passwd "$USER_NAME" | cut -d: -f6)" == "$DATA" ]] || fail 'Unexpected service identity'
  safe_dir "$ROOT" root 755
  safe_dir "$ROOT/releases" root 755
  safe_dir "$DATA" "$USER_NAME" 700
  safe_dir "$CONF" root 700
  safe_dir "$BACKUPS" root 700
  for p in "$UNIT" "$HELPER"; do
    [[ ! -L "$p" ]] || fail 'Unsafe existing service/helper link'
  done
  if [[ -e "$UNIT" ]]; then cmp -s "$UNIT" "$SRC/deploy/edge-tts-web.service" || fail 'Existing unit differs; manual review required'
  else install -o root -g root -m 0644 "$SRC/deploy/edge-tts-web.service" "$UNIT"; fi
  if [[ -e "$HELPER" ]]; then cmp -s "$HELPER" "$SRC/deploy/guarded-release.sh" || fail 'Existing helper differs; manual review required'
  else install -o root -g root -m 0750 "$SRC/deploy/guarded-release.sh" "$HELPER"; fi
  if [[ ! -e "$CONF/edge-tts-web.env" && ! -L "$CONF/edge-tts-web.env" ]]; then
    install -o root -g root -m 0600 "$SRC/deploy/edge-tts-web.env.example" "$CONF/edge-tts-web.env"
  fi
  python3 "$SRC/deploy/check-env.py" >/dev/null
  systemctl daemon-reload
  echo 'BOOTSTRAP=PASS SERVICE_NOT_STARTED'
  echo 'No login configuration needed. Verify the private environment and free loopback port before preflight.'
  DONE=1; exit 0
fi
for p in "$ROOT" "$ROOT/releases" "$DATA" "$CONF" "$BACKUPS"; do
  [[ -d "$p" && ! -L "$p" ]] || fail "Missing safe bootstrap path $p"
done
[[ "$(stat -c '%U:%a' "$ROOT")" == root:755 && "$(stat -c '%U:%a' "$ROOT/releases")" == root:755 && "$(stat -c '%U:%a' "$CONF")" == root:700 && "$(stat -c '%U:%a' "$BACKUPS")" == root:700 && "$(stat -c '%U:%a' "$DATA")" == "$USER_NAME:700" ]] || fail 'Bootstrap directory permissions changed'
[[ -f "$UNIT" && ! -L "$UNIT" && "$(stat -c '%U:%a' "$UNIT")" == root:644 ]] || fail 'Private systemd unit not installed'
cmp -s "$UNIT" "$SRC/deploy/edge-tts-web.service" || fail 'Unit changed; review separately'
[[ -f "$HELPER" && ! -L "$HELPER" && "$(stat -c '%U:%a' "$HELPER")" == root:750 ]] || fail 'Private deploy helper missing'
cmp -s "$HELPER" "$SRC/deploy/guarded-release.sh" || fail 'Installed helper differs from approved source; review and update separately'
PORT="$(python3 "$SRC/deploy/check-env.py")"
ACCOUNT_MODE="$(python3 "$SRC/deploy/check-env.py" --mode)"
if [[ "$ACCOUNT_MODE" == registered ]]; then
  python3 "$SRC/deploy/check-env.py" --approve-sha "$SHA" >/dev/null || fail "Registered release not authorized"
fi
if [[ -L "$ROOT/current" ]]; then
  OLD="$(readlink -f "$ROOT/current")"
  [[ "$OLD" =~ ^/srv/edge-tts-web/releases/[0-9a-f]{40}$ && -d "$OLD" ]] || fail 'Unexpected current release'
elif [[ -e "$ROOT/current" ]]; then fail 'Current must be a symlink'; fi
if systemctl is-active --quiet edge-tts-web.service; then
  WAS_ACTIVE=1
  [[ -n "$OLD" ]] || fail 'Unexpected running service without selected release'
  curl -fsS --max-time 8 "http://127.0.0.1:$PORT/healthz" | python3 -c 'import json,sys; x=json.load(sys.stdin); sys.exit(0 if x=={"ok":True,"service":"edge-tts-web"} else 1)' || fail 'Configured port does not identify active Edge TTS'
else
  [[ -z "$(ss -H -ltn "sport = :$PORT")" ]] || fail 'Configured loopback port occupied'
fi
if [[ "$MODE" == stage && "$WAS_ACTIVE" == 1 ]]; then
  fail "Drain Edge jobs and stop only edge-tts-web.service before staging; active upgrade gate pending backend integration"
fi
if [[ "$MODE" == stage && ( -n "$OLD" || -e "$DATA/jobs.sqlite3" || -L "$DATA/jobs.sqlite3" ) ]]; then
  python3 "$SRC/deploy/release-ready.py" --offline-state "$DATA" --account-mode "$ACCOUNT_MODE" || fail "Existing job state not safe for release"
fi
echo "PREFLIGHT=PASS SHA=$SHA ARCHIVE_SHA256=$DIGEST"
if [[ "$MODE" == preflight ]]; then DONE=1; exit 0; fi
curl -fsS --proto '=https' --connect-timeout 10 --max-time 25 \
  -H 'Accept: application/vnd.github+json' \
  "https://api.github.com/repos/dilshadshahsyed883-cmd/voice_clone/actions/workflows/edge-tts-source-tests.yml/runs?branch=main&event=push&head_sha=$SHA&per_page=20" \
  | python3 "$SRC/deploy/verify-ci.py" "$SHA"
STAGE="$ROOT/releases/$SHA"
[[ ! -e "$STAGE" && ! -L "$STAGE" ]] || fail 'Candidate already exists; inspect rather than overwrite'
install -d -o root -g root -m 0755 "$STAGE"
install -d -o root -g root -m 0755 "$STAGE/edge_tts"
tar -xf "$WORK/web.tar" -C "$STAGE/edge_tts" --no-same-owner
find "$STAGE" -type d -exec chmod 0755 {} +
find "$STAGE" -type f -exec chmod 0644 {} +
# Immutable shared dependency runtime, keyed by requirements and host interpreter.
RUNTIMES="$ROOT/runtimes"
safe_dir "$RUNTIMES" root 755
PIP_CACHE="$ROOT/pip-cache"
safe_dir "$PIP_CACHE" "$USER_NAME" 700
RUNTIME_KEY="$(
  {
    sha256sum "$STAGE/edge_tts/requirements.txt" | awk '{print $1}'
    python3 -VV
    sha256sum "$(readlink -f "$(command -v python3)")" | awk '{print $1}'
    uname -m
    cat /etc/os-release
  } | sha256sum | awk '{print $1}'
)"
RUNTIME="$RUNTIMES/$RUNTIME_KEY"
if [[ -e "$RUNTIME" || -L "$RUNTIME" ]]; then
  [[ -d "$RUNTIME" && ! -L "$RUNTIME" && "$(stat -c '%U:%a' "$RUNTIME")" == root:755 ]] || fail 'Unsafe cached runtime'
  [[ -f "$RUNTIME/.verified" && ! -L "$RUNTIME/.verified" && "$(stat -c '%U:%a' "$RUNTIME/.verified")" == root:644 && "$(cat "$RUNTIME/.verified")" == "$RUNTIME_KEY" ]] || fail 'Incomplete cached runtime; inspect before retry'
  [[ -z "$(find "$RUNTIME" -xdev ! -type l \( ! -user root -o -perm /022 \) -print -quit)" ]] || fail 'Cached runtime is writable or untrusted'
  echo 'DEPENDENCIES=REUSED'
else
  install -d -o "$USER_NAME" -g "$(id -gn "$USER_NAME")" -m 0755 "$RUNTIME"
  runuser -u "$USER_NAME" -- env -i PATH=/usr/bin:/bin HOME="$DATA" bash -c 'umask 022; exec python3 -m venv "$1"' _ "$RUNTIME"
  runuser -u "$USER_NAME" -- env -i PATH=/usr/bin:/bin HOME="$DATA" bash -c 'umask 022; exec "$1/bin/python" -m pip install --disable-pip-version-check --cache-dir "$3" -r "$2"' _ "$RUNTIME" "$STAGE/edge_tts/requirements.txt" "$PIP_CACHE"
  chown -hR root:root "$RUNTIME"
  chmod -R go-w "$RUNTIME"
  runuser -u "$USER_NAME" -- env -i PATH=/usr/bin:/bin HOME="$DATA" "$RUNTIME/bin/python" -m pip check
  printf '%s\n' "$RUNTIME_KEY" > "$RUNTIME/.verified"
  chmod 0644 "$RUNTIME/.verified"
  echo 'DEPENDENCIES=INSTALLED'
fi
ln -s "$RUNTIME" "$STAGE/.venv"
# Host-only smoke; full suite is the exact-SHA GitHub gate.
(
  cd "$STAGE"
  runuser -u "$USER_NAME" -- env -i PATH=/usr/bin:/bin HOME="$DATA" PYTHONDONTWRITEBYTECODE=1 "$STAGE/.venv/bin/python" -m pip check
  runuser -u "$USER_NAME" -- env -i PATH=/usr/bin:/bin HOME="$DATA" PYTHONDONTWRITEBYTECODE=1 "$STAGE/.venv/bin/python" -c 'import fastapi, uvicorn, httpx, sqlite3; from cryptography.fernet import Fernet; from edge_tts.run import create_app; from edge_tts.engine import render_job; create_app(start_worker=False, account_mode=False)'
)
echo 'VPS_RUNTIME_SMOKE=PASS'
[[ "$(remote_main)" == "$SHA" ]] || fail 'Main changed while testing; no promotion'
BACKUP="$(mktemp -d "$BACKUPS/release.XXXXXXXX")"
cp -p "$CONF/edge-tts-web.env" "$BACKUP/private-env"
cp -p "$UNIT" "$BACKUP/service"
cp -p "$HELPER" "$BACKUP/helper"
if [[ -e "$DATA/groq-encryption.key" || -L "$DATA/groq-encryption.key" ]]; then
  [[ -f "$DATA/groq-encryption.key" && ! -L "$DATA/groq-encryption.key" && "$(stat -c '%a' "$DATA/groq-encryption.key")" == 600 ]] || fail 'Unsafe Groq encryption key backup source'
  install -o root -g root -m 0600 "$DATA/groq-encryption.key" "$BACKUP/groq-encryption.key"
fi
printf '%s\n' "$OLD" > "$BACKUP/previous-release"
printf '%s\n' "$DIGEST" > "$BACKUP/archive-sha256"
python3 - "$DATA" "$BACKUP" <<'PY'
from pathlib import Path
import sqlite3, sys
from urllib.parse import quote
root, backup = Path(sys.argv[1]), Path(sys.argv[2]) / "sqlite"
for source in root.rglob("*.sqlite3"):
    if source.is_symlink() or not source.is_file() or source.resolve() != source:
        raise SystemExit("Unsafe SQLite source")
    target = backup / source.relative_to(root)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with sqlite3.connect("file:" + quote(str(source), safe="/") + "?mode=ro", uri=True, timeout=10) as old, sqlite3.connect(target) as saved:
        old.backup(saved)
    target.chmod(0o600)
print("SQLITE_BACKUP=PASS")
PY
[[ ! -e "$ROOT/.next-$SHA" && ! -L "$ROOT/.next-$SHA" ]] || fail 'Unexpected promotion link'
ln -s "$STAGE" "$ROOT/.next-$SHA"
mv -Tf "$ROOT/.next-$SHA" "$ROOT/current"
PROMOTED=1
systemctl restart edge-tts-web.service
BASE="http://127.0.0.1:$PORT"
for ((i=0;i<25;i++)); do
  if curl -fsS --max-time 2 "$BASE/healthz" | python3 -c 'import json,sys; x=json.load(sys.stdin); assert x=={"ok":True,"service":"edge-tts-web"}' 2>/dev/null; then break; fi
  sleep 1
done
curl -fsS --max-time 5 "$BASE/healthz" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)=={"ok":True,"service":"edge-tts-web"} else 1)'
[[ "$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BASE/")" == 200 ]] || fail 'Direct workspace unavailable'
for p in /static/app.js /static/style.css; do
  [[ "$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BASE$p")" == 200 ]] || fail "Workspace route failed: $p"
done
if [[ "$ACCOUNT_MODE" == registered ]]; then
  # Do not generate real accounts or send real email in an unattended probe.
  curl -fsS --max-time 5 "$BASE/api/session" | python3 -c 'import json,sys; x=json.load(sys.stdin); assert x=={"ok":False,"mode":"registered","account":None}'
  for p in /account /pricing /refer /affiliate /api/plans /api/payment/contact; do
    [[ "$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BASE$p")" == 200 ]] || fail "Public route failed: $p"
  done
  for p in /api/preferences /api/jobs /api/subscription /api/voices /api/account/me /api/admin/overview /admin; do
    [[ "$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BASE$p")" == 401 ]] || fail "Private route exposed: $p"
  done
  echo 'REGISTERED_UNAUTHENTICATED_PROBE=PASS; AUTHENTICATED_HTTPS_ACCEPTANCE_REQUIRED'
else
# Local HTTP cannot accept a Secure browser cookie. Acquire a signed cookie
# explicitly for this loopback probe; never relax Secure in the application.
COOKIE="$(curl -fsS --max-time 5 -D - -o /dev/null "$BASE/api/session" | tr -d '\r' | sed -n 's/^[Ss]et-[Cc]ookie: \(__Host-edge_session=[^;]*\).*/\1/p')"
[[ "$COOKIE" =~ ^__Host-edge_session=[a-f0-9.]+$ ]] || fail 'Session cookie missing'
for p in /api/preferences /api/jobs; do
  [[ "$(curl -sS --max-time 5 -o /dev/null -w '%{http_code}' "$BASE$p")" == 401 ]] || fail "Private route exposed: $p"
  [[ "$(curl -sS --max-time 5 -H "Cookie: $COOKIE" -o /dev/null -w '%{http_code}' "$BASE$p")" == 200 ]] || fail "Private route failed: $p"
done
unset COOKIE
fi
systemctl is-active --quiet edge-tts-web.service
DONE=1
echo "STAGED_SHA=$SHA BACKUP=$BACKUP PUBLIC_NGINX=UNCHANGED"
