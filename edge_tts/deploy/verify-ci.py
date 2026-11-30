"""Fail closed unless the exact main SHA passed the trusted push workflow."""
import json
import sys

def verified(payload, sha):
    if not isinstance(payload, dict) or not isinstance(payload.get("workflow_runs"), list):
        return False
    for run in payload["workflow_runs"]:
        if not isinstance(run, dict):
            continue
        if (run.get("head_sha") == sha and run.get("head_branch") == "main"
                and run.get("event") == "push" and run.get("status") == "completed"
                and run.get("conclusion") == "success"
                and run.get("path") == ".github/workflows/edge-tts-source-tests.yml"
                and run.get("repository", {}).get("full_name") == "dilshadshahsyed883-cmd/voice_clone"
                and run.get("head_repository", {}).get("full_name") == "dilshadshahsyed883-cmd/voice_clone"):
            return True
    return False

if __name__ == "__main__":
    try:
        ok = verified(json.load(sys.stdin), sys.argv[1])
    except (ValueError, TypeError, AttributeError, IndexError):
        ok = False
    if not ok:
        sys.exit("Exact main SHA has no successful source-test push workflow; deploy blocked")
    print("GITHUB_CI=PASS")
