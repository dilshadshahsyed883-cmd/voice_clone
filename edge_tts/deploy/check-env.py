"""Validate the root-only service environment and explicit registered release authorization."""
import argparse
from pathlib import Path
import re
import stat

ENV = Path("/etc/edge-tts-web/edge-tts-web.env")
APPROVAL = Path("/etc/edge-tts-web/registered-release.approval")
EXPECTED = {
    "EDGE_TTS_HOST": "127.0.0.1",
    "EDGE_TTS_PORT": "18875",
    "EDGE_TTS_PUBLIC_ORIGIN": "https://edge.scenebuilder.online",
    "EDGE_TTS_DATA_ROOT": "/var/lib/edge-tts-web",
    "EDGE_TTS_ACCESS_MODE": "public",
}
SMTP={"EDGE_TTS_SMTP_HOST","EDGE_TTS_SMTP_FROM","EDGE_TTS_SMTP_USER","EDGE_TTS_SMTP_PASSWORD","EDGE_TTS_SMTP_PORT"}
OPTIONAL={"EDGE_TTS_ACCOUNT_MODE","EDGE_TTS_BASIC_VOICES","EDGE_TTS_GOOGLE_CLIENT_ID"}

def private_file(path):
    if path.is_symlink() or not path.is_file():
        raise SystemExit("Required root-only configuration missing")
    st=path.stat()
    if st.st_uid!=0 or stat.S_IMODE(st.st_mode)!=0o600 or st.st_nlink!=1:
        raise SystemExit("Unsafe configuration permissions")
    return path.read_text()

def parse(text):
    values={}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"): continue
        key,sep,value=line.partition("=")
        # Support simple literal assignments only; avoid ambiguous shell/systemd
        # quoting, whitespace, backslash continuations or control characters.
        if not sep or key in values or not re.fullmatch(r"[A-Z][A-Z0-9_]*",key) or not re.fullmatch(r"[\x21-\x7e]+",value) or any(c in value for c in "\"'\\"):
            raise SystemExit("Invalid environment format")
        values[key]=value
    return values

def validate(values):
    if any(values.get(k)!=v for k,v in EXPECTED.items()):
        raise SystemExit("Unexpected Edge environment identity")
    mode=values.get("EDGE_TTS_ACCOUNT_MODE","anonymous")
    if mode not in ("anonymous","registered"):
        raise SystemExit("Invalid account mode")
    allowed=set(EXPECTED)|OPTIONAL|(SMTP if mode=="registered" else set())
    if set(values)-allowed:
        raise SystemExit("Unexpected Edge environment keys")
    if mode=="registered" and (not SMTP.issubset(values) or values["EDGE_TTS_SMTP_PORT"] not in ("465","587")):
        raise SystemExit("Registered mode requires TLS SMTP configuration")
    if "EDGE_TTS_BASIC_VOICES" in values and not re.fullmatch(r"[A-Za-z0-9-]{1,100}(,[A-Za-z0-9-]{1,100})*",values["EDGE_TTS_BASIC_VOICES"]):
        raise SystemExit("Invalid basic voice configuration")
    if "EDGE_TTS_GOOGLE_CLIENT_ID" in values and not re.fullmatch(r"[A-Za-z0-9._-]{20,256}",values["EDGE_TTS_GOOGLE_CLIENT_ID"]):
        raise SystemExit("Invalid Google OAuth client ID")
    return mode

def check_approval(text,sha):
    # Human attestations, not proof of license or actual verification.
    values=parse(text)
    required={"APPROVED_SHA":sha,"COMMERCIAL_PROVIDER_AUTHORIZED":"yes","SMTP_DELIVERY_VERIFIED":"yes",
              "POLICIES_APPROVED":"yes","HTTPS_STAGING_VERIFIED":"yes","MAINTENANCE_GATE_VERIFIED":"yes",
              "ROLLBACK_PLAN_APPROVED":"yes"}
    if not re.fullmatch(r"[0-9a-f]{40}",sha) or values!=required:
        raise SystemExit("Registered release authorization is missing or does not match SHA")

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",action="store_true")
    parser.add_argument("--approve-sha")
    args=parser.parse_args()
    mode=validate(parse(private_file(ENV)))
    if args.approve_sha and mode=="registered":
        check_approval(private_file(APPROVAL),args.approve_sha)
    print(mode if args.mode else EXPECTED["EDGE_TTS_PORT"])

if __name__=="__main__":main()
