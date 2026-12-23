"""Single-attempt, bounded HTTP adapters for the existing PNA and WP contracts."""
from urllib.parse import urlparse
import re

import requests
from urllib3.exceptions import NewConnectionError
from health_bridge import fields as health_metadata


def endpoint_allowed(url, local_http=False):
    try:
        p = urlparse(url)
        return bool(p.hostname and not p.username and not p.password and not p.fragment and
                    ((p.scheme == "https" and p.port in (None, 443)) or
                     (local_http and p.scheme == "http" and p.hostname in ("localhost", "127.0.0.1", "::1"))))
    except ValueError:
        return False


def public_link(value):
    if not isinstance(value, str):
        return None
    try:
        p = urlparse(value)
        if p.scheme in ("https", "http") and p.hostname and not p.username and not p.password:
            return value
    except ValueError:
        pass
    return None


def first_media(article, kind):
    candidates = article.get(kind + "s") or []
    if not isinstance(candidates, list):
        candidates = []
    for value in [article.get(kind + "_url"), article.get(kind)] + candidates:
        value = public_link(value)
        if value:
            return value
    return None


def government_metadata(article):
    if article.get("government_official") is not True:
        return {}
    return {key:article[key] for key in ("government_official","government_region","topics","tags") if key in article}


def agent_metadata(article):
    """Explicit producer identity; legacy bridge markers only, never category."""
    key = article.get("agent_key")
    if not key:
        if article.get("health_inbox") is True:
            key = "health"
        elif article.get("government_inbox") is True:
            key = "government"
    return {"agent_key": key} if isinstance(key, str) and key.strip() else {}


def pna_payload(job):
    a, text = job["article"], job["prepared"]
    return {"items": [{
        **government_metadata(a),
        **health_metadata(a),
        **agent_metadata(a),
        "id": str(a["id"]), "source_type": str(a.get("source_type") or "unknown")[:40],
        "source_name": str(a.get("source_name") or a.get("source") or "نەناسراو")[:190],
        "title": text["title"][:700], "content": text["body"][:200000],
        "prepared_method": str(a.get("prepared_method") or "unknown")[:40],
        "link": public_link(a.get("link")), "image_url": first_media(a, "image"),
        "audio_url": first_media(a, "audio"),
        "author": str(a.get("author") or a.get("source_byline") or "")[:190] or None,
        "source_published_at": a.get("source_published_at"),
    }]}


def wordpress_payload(job):
    a, text = job["article"], job["prepared"]
    images = a.get("images") or []
    images = images if isinstance(images, list) else []
    media, seen = [], set()
    for kind, urls in (("image", [first_media(a, "image")] + images[:10]),
                       ("video", [a.get("video_url") or a.get("video")])):
        for url in urls:
            url = public_link(url)
            if url and url.startswith("https://") and url not in seen:
                seen.add(url)
                media.append({"type": kind, "url": url, "alt": text["title"]})
    return {**government_metadata(a), "id": str(a["id"]), "title": text["title"], "body": text["body"],
            "source": str(a.get("source_name") or a.get("source") or "Telegram"),
            "source_url": public_link(a.get("link")) or "",
            "image_url": first_media(a, "image") or "",
            "media": media, "published_at": job["created_at"]}


def never_connected(exc):
    """True only when no connection was opened, so the request cannot have arrived."""
    cause = exc.args[0] if exc.args else None
    return isinstance(getattr(cause, "reason", cause), NewConnectionError)


def send_json(dest, job, endpoint, token, local_http=False):
    from sorani_quality import delivery_issue
    if delivery_issue(job["prepared"].get("title"), job["prepared"].get("body"), job["article"].get("prepared_method")):
        return "manual_review", "translation_pending", 0
    if not token or not endpoint_allowed(endpoint, local_http):
        return "manual_review", "missing_or_invalid_destination_config", 0
    # Fail before sending rather than silently truncate a prepared report.
    if dest == "pna" and (len(job["prepared"]["title"]) > 700 or len(job["prepared"]["body"]) > 200000):
        return "manual_review", "pna_payload_exceeds_contract", 0
    if dest == "pna":
        headers = {"Authorization": "Bearer " + token}
        payload = pna_payload(job)
    elif dest == "wordpress":
        headers = {"X-WM-News-Key": token}
        payload = wordpress_payload(job)
    else:
        raise ValueError("unknown JSON destination")
    headers.update({"Accept": "application/json", "Content-Type": "application/json",
                    "Idempotency-Key": str(job["article"]["id"])})
    try:
        response = requests.post(endpoint, headers=headers, json=payload,
                                 timeout=(4, 15), allow_redirects=False)
    except requests.ConnectTimeout:
        return "retry", "connection_timeout", 0
    except requests.RequestException as exc:
        if never_connected(exc):
            return "retry", "connection_not_established", 0
        # The API may have committed the article before the response was lost.
        return "uncertain", type(exc).__name__, 0
    if response.status_code == 429:
        try:
            delay = int(response.headers.get("Retry-After", "60"))
        except ValueError:
            delay = 60
        return "retry", "rate_limited", max(60, delay)
    if response.status_code in (400, 401, 403, 404, 405, 413, 415, 422):
        reason = "http_" + str(response.status_code)
        if response.status_code == 422:
            try:
                validation_result = response.json()
            except ValueError:
                validation_result = {}
            errors = validation_result.get("errors") if isinstance(validation_result, dict) else None
            if isinstance(errors, dict):
                fields = []
                for field in sorted(errors)[:3]:
                    token = re.sub(r"[^A-Za-z0-9]+", "_", str(field)).strip("_")[:32]
                    if token:
                        fields.append(token)
                if fields:
                    reason += "_" + "_".join(fields)
        return "manual_review", reason[:120], 0
    if response.status_code not in (200, 201):
        return "uncertain", "http_" + str(response.status_code), 0
    try:
        result = response.json()
    except ValueError:
        return "uncertain", "non_json_acknowledgment", 0
    if not isinstance(result, dict):
        return "uncertain", "invalid_acknowledgment", 0
    if dest == "pna" and result.get("accepted") != 1:
        return "uncertain", "pna_acknowledgment_mismatch", 0
    if dest == "wordpress":
        post_id = result.get("post_id") or result.get("id")
        explicit = result.get("success") is True or result.get("ok") is True or (
            isinstance(post_id, int) and not isinstance(post_id, bool) and post_id > 0)
        if not explicit or result.get("success") is False or result.get("ok") is False or result.get("error") or result.get("errors"):
            return "uncertain", "wordpress_acknowledgment_mismatch", 0
    return "delivered", "api_acknowledged", 0
