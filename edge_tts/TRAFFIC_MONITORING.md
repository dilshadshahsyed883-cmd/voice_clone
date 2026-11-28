# Edge TTS — VPS traffic monitoring

## Verified operational record — 2026-11-28

Edge-only Nginx access logging was enabled on the VPS at approximately 11:36 PKT (06:36 UTC). The operator confirmed Nginx syntax validation, reload, HTTPS health response and a browser visit in the separate log. The active application SHA reported before this change was `6484dfca0f5d150e7a19a0cdb91028581e8be704`. This is a documentation record of the operator's verification, not a new deployment.

- Host: `https://edge.scenebuilder.online`
- Live Nginx site: `/etc/nginx/sites-enabled/edge-tts-web` (use its actual symlink target if present).
- Edge access log: `/var/log/nginx/edge-access.log`, standard `combined` format.
- Both HTTP and HTTPS Edge server blocks receive the directive. No Concat, ClipCutter, application service or GPU changes are needed.

## One-time setup / restore if missing

Already completed on the VPS; do not rerun unnecessarily. Run each command separately. Check the live site path and inspect the configuration before restoring.

```bash
sudo cp -aL /etc/nginx/sites-enabled/edge-tts-web /root/edge-tts-web-backup-$(date +%Y%m%d-%H%M%S)
sudo sed -i --follow-symlinks -e '/access_log \/var\/log\/nginx\/edge-access.log/d' -e '/server_name edge\.scenebuilder\.online;/a\    access_log /var/log/nginx/edge-access.log combined;' /etc/nginx/sites-enabled/edge-tts-web
sudo nginx -t && sudo systemctl reload nginx
curl -fsS https://edge.scenebuilder.online/healthz && echo
sudo ls -lh /var/log/nginx/edge-access.log && sudo tail -n 5 /var/log/nginx/edge-access.log
```

If validation fails, do not reload; restore the saved site content and validate again. If the Nginx site is regenerated during a future cutover, recheck this directive; application staging itself should leave public Nginx unchanged.

## Final tested traffic report command

```bash
sudo awk '{
    path=$7
    sub(/\?.*/, "", path)
    if(path=="/healthz") next
    total++
    ips[$1]=1
    bytes+=$10
    if($6=="\"GET" && path=="/" && $9==200) visits++
    if(path ~ /^\/api\//) api++
    if($6=="\"POST" && path=="/api/generate") tts++
    if($9>=400) errors++
    if($9==429) limited++
}
END {
    print "Total Requests:", total+0
    print "Unique IPs:", length(ips)
    print "Homepage Visits:", visits+0
    print "API Requests:", api+0
    print "TTS Requests:", tts+0
    print "Failed Requests:", errors+0
    print "Rate Limited:", limited+0
    printf "Response Data: %.2f MB\n", bytes/1048576
}' /var/log/nginx/edge-access.log
```

Live monitoring: `sudo tail -f /var/log/nginx/edge-access.log` (Ctrl+C stops viewing only).

## Verified browser test result

```text
Total Requests: 6
Unique IPs: 1
Homepage Visits: 1
API Requests: 3
TTS Requests: 0
Failed Requests: 0
Rate Limited: 0
Response Data: 0.04 MB
```

The six requests were the homepage, two static files and three API requests. Health checks were excluded. Query strings are removed before counting paths, including the tested `/?utm_source=chatgpt.com` homepage URL.

## Interpretation and maintenance

- Counts cover the current log only, starting at setup or the last rotation. Earlier mixed Nginx logs cannot be reliably attributed to Edge from the observed format. The report does not include rotated logs.
- Unique IPs are not exact human users. Bots, proxies, NAT and HTTP redirects can affect counts. Homepage visits count successful GET requests, not sessions. TTS requests count POSTs to the exact `/api/generate` route, not completed jobs; other API routes are counted in API requests.
- Failed Requests are HTTP status >=400, including rate limits. Response Data is response-body bytes divided by 1,048,576 (MiB, labeled MB in the tested command); not total network bandwidth.
- Verify Nginx logrotate covers the Edge log (including safe reopen and retention), and restrict access because access logs contain IPs, URLs and user agents. Initial observed permissions were root:root 0644; review and tighten to the site's administrator-only log policy. Do not publish raw logs in GitHub. These maintenance checks were not yet verified or applied.
- A private admin analytics dashboard is a possible future feature only; it is not implemented or approved by this record.
