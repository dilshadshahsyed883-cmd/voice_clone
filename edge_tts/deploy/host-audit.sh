#!/usr/bin/env bash
# Read-only host audit. No service control or config writes.
set -Eeuo pipefail
if [[ "$EUID" != 0 ]]; then echo "Run with sudo for Nginx visibility" >&2; exit 1; fi
nginx -t >/dev/null 2>&1 && echo NGINX=PASS || echo NGINX=FAIL
echo '=== DNS ==='
getent ahostsv4 edge.scenebuilder.online | awk '{print $1}' | sort -u || true
echo '=== EXISTING EDGE_TTS ROUTE ==='
nginx -T 2>/dev/null | awk '/^[[:space:]]*server_name[[:space:]]/ && /edge\.scenebuilder\.online([[:space:];]|$)/ {print "EDGE_TTS_ROUTE=PRESENT"}' || true
echo '=== LISTENERS ==='
ss -ltn
echo '=== PROPOSED EDGE PORT 18875 ==='
ss -H -ltn 'sport = :18875'
echo '=== RESOURCES ==='
free -m
df -h /
echo '=== SERVICE STATE ==='
systemctl show edge-tts-web.service -p LoadState -p ActiveState || true
echo 'CHANGES=NONE'
