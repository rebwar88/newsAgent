"""Secret-safe readiness checks. No actor run, no publishing, no state mutation."""
import json
import os
import subprocess
from pathlib import Path
import requests
from cryptography.fernet import Fernet
from json_state import legacy_snapshot, STATE_REF

def enabled(name):
    return os.getenv(name,"").lower()=="true"

def monthly_room(token):
    """Say which monthly budgets the account can carry. This log is public, so no amounts."""
    try:
        r=requests.get("https://api.apify.com/v2/users/me/limits",
                       headers={"Authorization":"Bearer "+token},timeout=12,allow_redirects=False)
        r.raise_for_status()
        data=r.json()["data"]
        limit=float(data["limits"]["maxMonthlyUsageUsd"])
        used=float(data["current"]["monthlyUsageUsd"])
    except (requests.RequestException,ValueError,KeyError,TypeError) as exc:
        return {"account_limits":type(exc).__name__}
    return {"account_limits":"ok","monthly_limit_covers_usd":[x for x in (4.5,9,18,27,45) if limit>=x],
            "over_half_used":used>limit/2}


def main():
    token=os.getenv("GOVERNMENT_APIFY_TOKEN","")
    media=os.getenv("APIFY_TOKEN","")
    key=os.getenv("NEWSAGENT_JSON_KEY","")
    result={"government_token_present":bool(token),"separate_token":bool(token and token!=media),
            "government_enabled":enabled("GOVERNMENT_AGENT_ENABLED"),
            "authorized":enabled("GOVERNMENT_APIFY_AUTHORIZED"),
            "encrypted_mode":enabled("INDEPENDENT_DISTRIBUTION_ENABLED"),
            "bootstrap_requested":enabled("NEWSAGENT_JSON_BOOTSTRAP"),
            "key_valid":False,"legacy_ready":False,"remote_state":"unknown","actor_metadata":"not_checked"}
    try:
        Fernet(key.encode("ascii"))
        result["key_valid"]=True
    except (ValueError,TypeError,UnicodeError):
        pass
    try:
        result["remote_state"]="present" if subprocess.check_output(
            ["git","ls-remote","--heads","origin",STATE_REF],stderr=subprocess.DEVNULL,timeout=20).strip() else "absent"
    except (OSError,subprocess.SubprocessError):
        pass
    try:
        state,seen=legacy_snapshot(Path("."))
        result["legacy_ready"]=True
        result["legacy_pending"]=len(state.get("pending_items",[]))
    except Exception:
        pass
    if result["separate_token"]:
        # Read-only authentication must work before enabling paid collection.
        try:
            identity = requests.get("https://api.apify.com/v2/users/me",
                headers={"Authorization":"Bearer "+token},timeout=12,allow_redirects=False)
            result["government_auth"]="http_"+str(identity.status_code)
        except requests.RequestException:
            result["government_auth"]="transport_error"
        try:
            # Metadata access cannot prove paid-run eligibility; never start Actor.
            r=requests.get("https://api.apify.com/v2/acts/topapi~facebook-page-posts-scraper",
                           headers={"Authorization":"Bearer "+token},timeout=12,allow_redirects=False)
            result["actor_metadata"]="http_"+str(r.status_code)
        except requests.RequestException:
            result["actor_metadata"]="transport_error"
        result.update(monthly_room(token))
    print("GOVERNMENT_READINESS "+json.dumps(result,sort_keys=True))
if __name__=="__main__":
    main()
