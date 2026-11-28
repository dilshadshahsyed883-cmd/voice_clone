"""Strict private environment identity; prints only the loopback port."""
from pathlib import Path
import stat

ENV = Path("/etc/edge-tts-web/edge-tts-web.env")
EXPECTED = {
    "EDGE_TTS_HOST": "127.0.0.1",
    "EDGE_TTS_PORT": "18875",
    "EDGE_TTS_PUBLIC_ORIGIN": "https://edge.scenebuilder.online",
    "EDGE_TTS_DATA_ROOT": "/var/lib/edge-tts-web",
    "EDGE_TTS_ACCESS_MODE": "public",
}

def main():
    if ENV.is_symlink() or not ENV.is_file():
        raise SystemExit("Edge environment missing")
    st = ENV.stat()
    if st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o600 or st.st_nlink != 1:
        raise SystemExit("Unsafe Edge environment permissions")
    values = {}
    for line in ENV.read_text().splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep or key in values:
            raise SystemExit("Invalid environment format")
        values[key] = value
    if values != EXPECTED:
        raise SystemExit("Unexpected Edge environment identity")
    print(EXPECTED["EDGE_TTS_PORT"])

if __name__ == "__main__":
    main()
