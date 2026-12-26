"""Microsoft Translator, used only when the free Google translation does not answer.

The Azure resource is on the Free F0 tier: 2 million characters a month and no
charge. This module stops below that, and spreads the month's characters over
its days so that a bad day cannot use them all.
"""
import calendar
import os
import threading
from datetime import datetime, timezone

import requests

ENDPOINT = "https://api.cognitive.microsofttranslator.com/translate"
SORANI = "ku"  # Microsoft's code for Central Kurdish; Northern Kurdish is "kmr"
MONTHLY_CHARACTERS = 1_800_000

_lock = threading.Lock()
_usage = None  # the part of the publication state that counts characters
_stopped = False


def start(state):
    """Count this run's characters in the saved state. Without it nothing is sent."""
    global _usage, _stopped
    _usage = state.setdefault("microsoft_translator", {"month": "", "characters": 0})
    _stopped = False


def _reserve(count, now=None):
    now = now or datetime.now(timezone.utc)
    if _usage is None:
        return False
    with _lock:
        month = now.strftime("%Y-%m")
        if _usage["month"] != month:
            _usage.update(month=month, characters=0)
        days = calendar.monthrange(now.year, now.month)[1]
        if _usage["characters"] + count > MONTHLY_CHARACTERS * now.day // days:
            return False
        # Counted before sending: a request without an answer may have been used too.
        _usage["characters"] += count
        return True


def translate(text):
    """Return (Sorani text or None, reason it failed or None)."""
    global _stopped
    key = os.getenv("AZURE_TRANSLATOR_KEY", "").strip()
    if not key or _stopped:
        return None, None
    if not _reserve(len(text)):
        return None, "microsoft_budget"
    try:
        res = requests.post(
            ENDPOINT, params={"api-version": "3.0", "to": SORANI}, json=[{"Text": text}], timeout=10,
            headers={"Ocp-Apim-Subscription-Key": key,
                     "Ocp-Apim-Subscription-Region": os.getenv("AZURE_TRANSLATOR_REGION", "northeurope")})
        if not res.ok:
            # A refused key or a used-up quota stays that way for the rest of the round.
            _stopped = res.status_code in (401, 403, 429)
            return None, f"microsoft_http_{res.status_code}"
        return res.json()[0]["translations"][0]["text"].strip() or None, None
    except (requests.RequestException, ValueError, LookupError, TypeError, AttributeError) as exc:
        return None, f"microsoft_{type(exc).__name__}"


if __name__ == "__main__":
    # Manual check of the key: one short sentence, not counted in the saved state.
    start({})
    translated, reason = translate("العراق: وزارة الداخلية تؤكد أن قطعاتها الأمنية ستؤدي واجباتها بكل مهنية وحزم")
    print(translated or f"No translation: {reason or 'the key is missing'}")
    raise SystemExit(0 if translated else 1)
