"""Run the news agent and deliver its complete execution log to a private Telegram group.

Uses Telegram Bot API only; never calls Gemini for monitoring.
"""
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

import requests


def redact(value):
    for name in ("GEMINI_API_KEY", "OPENROUTER_API_KEY", "APIFY_TOKEN", "GOVERNMENT_APIFY_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "TELEGRAM_LOG_CHAT_ID", "PAYAM_AGGREGATOR_INGEST_TOKEN", "DASHBOARD_NEWS_API_KEY", "NEWSAGENT_JSON_KEY"):
        secret = os.getenv(name, "")
        if secret:
            value = value.replace(secret, "[REDACTED]")
    value = re.sub(r"bot[0-9]{5,}:[A-Za-z0-9_-]{20,}", "bot[REDACTED]", value)
    return value


def private_summary(value):
    """Keep only aggregate operational counters in logs from the private store."""
    patterns = (
        r"Checking for new articles\.\.\.",
        r"Found \d+ new items\.",
        r"Pending queue: \d+ articles\.",
        r"Dropped \d+ stale or blocked articles from the queue\.",
        r"Collection relevance: \d+/\d+ candidates accepted\.",
        r"Completed run\. Prepared \d+ articles for independent delivery\.",
        r"Encrypted JSON checkpoint ready\.",
        r'GOVERNMENT_OCR (?:unavailable|[A-Za-z0-9_ .,:{}"+\-]+)',
        r'GOVERNMENT_APIFY_HEALTH [A-Za-z0-9_~ .,:{}"+\-]+',
        r"Private state initialization failed: [A-Za-z_][A-Za-z0-9_]*",
        r"DISTRIBUTION_COUNTS \{[A-Za-z0-9_\" :,{}]+\}",
        r"DISTRIBUTION_PENDING \{[A-Za-z0-9_\" :,{}]+\}",
    )
    return "\n".join(line for line in value.splitlines()
                     if any(re.fullmatch(pattern, line) for pattern in patterns)) + "\n"


def main():
    started = datetime.now(timezone.utc)
    result = subprocess.run([sys.executable, "-u", "main.py"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    finished = datetime.now(timezone.utc)
    body = redact(result.stdout)
    if os.getenv("INDEPENDENT_DISTRIBUTION_ENABLED", "false").lower() == "true":
        body = private_summary(body)
    print(body, end="", flush=True)
    run_url = os.getenv("GITHUB_SERVER_URL", "https://github.com") + "/" + os.getenv("GITHUB_REPOSITORY", "rebwar88/newsAgent") + "/actions/runs/" + os.getenv("GITHUB_RUN_ID", "")
    header = (
        "NewsAgent full execution log\n"
        f"Started UTC: {started.isoformat()}\n"
        f"Finished UTC: {finished.isoformat()}\n"
        f"Exit code: {result.returncode}\n"
        f"Workflow: {run_url}\n"
        "----------------------------------------\n"
    )
    log_text = header + body
    with open("newsagent_run.log", "w", encoding="utf-8") as f:
        f.write(log_text)

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    chat = os.getenv("TELEGRAM_LOG_CHAT_ID")
    if token and chat:
        endpoint = f"https://api.telegram.org/bot{token}/sendDocument"
        caption = ("❌ NewsAgent failed" if result.returncode else "📋 NewsAgent execution log") + "\n" + run_url
        try:
            with open("newsagent_run.log", "rb") as f:
                response = requests.post(endpoint, data={"chat_id": chat, "caption": caption[:1024]}, files={"document": ("newsagent_run.log", f, "text/plain")}, timeout=30)
            if not response.ok:
                print(f"Log delivery failed: HTTP {response.status_code}; verify Telegram group Chat ID and bot permissions.")
            else:
                print("Detailed log delivered to Telegram group.")
        except requests.RequestException as exc:
            print(f"Log delivery transport failed: {type(exc).__name__}")
    else:
        print("Telegram group logs not configured: add TELEGRAM_LOG_CHAT_ID as GitHub Actions secret.")
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
