"""Editorial policy: topic matching (priority) and duplicate detection across sources and languages."""
from functools import lru_cache
import hashlib
import json
import os
import re
import unicodedata
import zlib
from datetime import datetime, timedelta, timezone

POLICY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "editorial_policy.json")
DEFAULT_POLICY = {"unmatched_max_age_minutes": 30,
                  "duplicate": {"window_hours": 48, "jaccard": 0.45, "overlap": 0.6, "overlap_without_numbers": 0.75},
                  "topics": {}, "world_events": {}, "local_desk": {}}
MAX_FINGERPRINTS = 120
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_policy_cache = None


def load_policy():
    global _policy_cache
    if _policy_cache is None:
        try:
            with open(POLICY_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            policy = dict(DEFAULT_POLICY)
            policy.update({k: v for k, v in loaded.items() if k in DEFAULT_POLICY})
            policy["duplicate"] = {**DEFAULT_POLICY["duplicate"], **loaded.get("duplicate", {})}
            _policy_cache = policy
        except (OSError, ValueError, AttributeError):
            print("Editorial policy unreadable; using defaults.")
            _policy_cache = DEFAULT_POLICY
    return _policy_cache


def normalize(text):
    text = unicodedata.normalize("NFKC", str(text or "")).lower().translate(_DIGITS)
    text = text.replace("ي", "ی").replace("ى", "ی").replace("ك", "ک").replace("ۀ", "ه").replace("ة", "ە")
    # Older Kurdish spelling writes "ە" as "ه" with a zero-width non-joiner ("هه‌ولێر").
    text = text.replace("ه\u200c", "ە")
    text = re.sub(r"[\u064B-\u065F\u0670\u200c\u200d\u0640]", "", text)
    text = text.translate(str.maketrans("أإآٱە", "ااااە"))
    text = re.sub(r"https?://\S+|www\.\S+|@\w+|#\w+", " ", text)
    return " ".join(re.sub(r"[^\w\s$]", " ", text).split())


@lru_cache(maxsize=None)
def _term_pattern(term):
    """Compiled once per policy term: compiling again for every story took a minute per round."""
    key = normalize(term).strip()
    if not key:
        return None
    if re.search(r"[\u0600-\u06ff]", key):
        # Recognize common attached conjunctions/articles and Kurdish/Persian endings,
        # but do not match arbitrary substrings (e.g. country names inside another word).
        return re.compile(r"(?<!\w)(?:و|ب|ل|ال|وال|بال|لل)?"
                          + re.escape(key) + r"(?:ی|یە|یی|ە|ەکە|ەکان|کان|ان|ها|های|دا|یدا|ەدا|ەوە|یەوە)?(?!\w)")
    return re.compile(r"(?<!\w)" + re.escape(key) + r"(?!\w)")


def _term_matches(norm, term):
    pattern = _term_pattern(term)
    return bool(pattern and pattern.search(norm))


REGIONAL_TOPICS = {
    "kurdistan", "kurdish_people_four_parts", "iraq", "iraqi_people_and_institutions",
    "kurdistan_public_affairs", "iran", "iran_us_war", "syria", "turkey", "saudi_arabia", "jordan",
    "middle_east", "islamic_world",
}


def assess_relevance(title, body=""):
    """Explainable local-first ranking, independent of AI and source identity."""
    title = str(title or "").strip()
    body = str(body or "").strip()
    if not title:
        title = body.split("\n", 1)[0][:200]
    lead = body[:1200]
    headline_topics = set(match_topics(title)) & REGIONAL_TOPICS
    lead_topics = set(match_topics(lead)) & REGIONAL_TOPICS
    topics = headline_topics | lead_topics
    local = {"kurdistan", "kurdish_people_four_parts", "iraq", "iraqi_people_and_institutions",
             "kurdistan_public_affairs"}
    score = min(100, (80 if headline_topics & local else 65 if headline_topics else
                      55 if lead_topics & local else 40 if lead_topics else 0)
                + (10 if headline_topics & lead_topics and body != title else 0))
    all_topics = set(match_topics(title + " " + lead))
    return {"score": score, "topics": sorted(topics),
            "headline_topics": sorted(headline_topics), "lead_topics": sorted(lead_topics),
            "regional_match": bool(topics), "all_topics": sorted(all_topics)}


def local_desk_match(item):
    """A story by an Iraqi or Kurdistan newsroom about home, although it names no place.

    A local publisher writes "the oil ministry" or "the traffic police" without
    saying of which country. The same words from a foreign publisher prove
    nothing, so they count only for the newsrooms in "local_desk" of
    editorial_policy.json. A headline that names a foreign place stays out.
    """
    rules = load_policy().get("local_desk") or {}
    names = {str(item.get("source_name") or ""), str(item.get("source") or "")}
    names |= {channel for name in names for channel in re.findall(r"@(\w+)", name)}
    if not rules or not names & set(rules["newsrooms"]):
        return False
    body = str(item.get("content") or "").strip()
    title = str(item.get("title") or "").strip() or body.split("\n", 1)[0][:200]
    if _any_term(normalize(title), rules["foreign"]):
        return False
    return _any_term(normalize(title + " " + body[:400]), rules["any"])


def world_event(title, now=None):
    """Key of a major event outside the region ("war:ukraine", "disaster", ...), or "".

    Major events only: war between states, a truce or coup, a strong
    or deadly earthquake, and disasters with many deaths. Only the headline counts,
    because a passing mention in the text is not the event. Word lists and limits
    are in editorial_policy.json under "world_events".
    """
    rules = load_policy().get("world_events") or {}
    raw = str(title or "").strip()[:300]
    norm = normalize(raw)
    # A question or a retrospective reports no new event.
    if not rules or re.search(r"[?؟]", raw) or _any_term(norm, rules["excluded"]) or _names_past_year(norm, now):
        return ""
    if _any_term(norm, rules["tsunami"]):
        return "disaster:tsunami"
    deaths = _death_count(norm, rules["deaths"])
    if _any_term(norm, rules["earthquake"]):
        # "7.1" is a strength; a bare "7" only beside the word (seven may also be injured).
        magnitude = max((float(n) for pair in re.findall(
            r"(?<![\d.])(\d\.\d)(?![\d.])|(?:magnitude|بقوة|بقوه|بزرگی|شدت|بەهێزی|گوڕی|هێزی)\s+(\d)(?![\d.])",
            raw.lower().translate(_DIGITS).replace(",", ".").replace("٫", ".")) for n in pair if n), default=0)
        return "disaster:earthquake" if magnitude >= rules["min_magnitude"] or deaths >= rules["min_deaths"] else ""
    theatre = next((name for name, words in rules["theatres"].items() if _any_term(norm, words)), "")
    if _any_term(norm, rules["upheaval"]):
        return "upheaval:" + theatre
    if theatre and _any_term(norm, rules["deal"]):
        return "truce:" + theatre
    if theatre and _any_term(norm, rules["attack"]):
        return "war:" + theatre
    if deaths >= rules["min_deaths"] and _any_term(norm, rules["disaster"]):
        return "disaster:" + str(deaths)
    return ""


def _any_term(norm, words):
    return any(_term_matches(norm, word) for word in words)


def _names_past_year(norm, now=None):
    year = (now or datetime.now(timezone.utc)).year
    # Persian years begin in March, so the running one is 622 or 621 behind.
    return any(int(n) < (year if int(n) >= 1900 else year - 622)
               for n in re.findall(r"(?<!\d)(1[34]\d\d|19\d\d|20\d\d)(?!\d)", norm))


def _death_count(norm, words):
    """Largest number close to a word for deaths ("death toll in Peru rises to 73")."""
    tokens = norm.split()
    found = 0
    for index, token in enumerate(tokens):
        if token.isdigit() and len(token) <= 6 and _any_term(
                " ".join(tokens[max(0, index - 6):index + 4]), words):
            found = max(found, int(token))
    return found


def match_topics(text):
    """Names of the policy topics the text belongs to (empty list = not a wanted topic)."""
    return list(_matched_topics(normalize(text)))


@lru_cache(maxsize=4096)
def _matched_topics(norm):
    """A story is checked by its desk and again by the shared intake; the answer is the same."""
    def has(words):
        return any(_term_matches(norm, w) for w in words)
    matched = []
    for name, spec in load_policy().get("topics", {}).items():
        if ("any" in spec and has(spec["any"])) or ("all" in spec and all(has(group) for group in spec["all"])):
            matched.append(name)
    return tuple(matched)


def fingerprint(text, kind="final"):
    """Compact bottom-k sketch of a text. kind "raw" (source language) keeps less data than "final" (Sorani)."""
    tokens = normalize(text).split()
    grams = sorted({zlib.crc32(" ".join(tokens[i:i + 3]).encode("utf-8")) for i in range(max(0, len(tokens) - 2))})
    fp = {"k": kind, "h": hashlib.sha1(" ".join(tokens).encode("utf-8")).hexdigest()[:16], "g": grams[:30 if kind == "raw" else 40]}
    if kind == "final":
        fp["w"] = sorted({zlib.crc32(t.encode("utf-8")) for t in tokens if len(t) >= 4})[:40]
        fp["n"] = sorted({t for t in tokens if t.isdigit() and len(t) >= 2})[:12]
    return fp


def similar(a, b, cfg=None):
    cfg = cfg or load_policy()["duplicate"]
    if a["h"] == b["h"]:
        return True
    ga, gb = set(a["g"]), set(b["g"])
    if ga and gb and len(ga & gb) / len(ga | gb) >= cfg["jaccard"]:
        return True
    if "w" not in a or "w" not in b:
        return False
    wa, wb = set(a["w"]), set(b["w"])
    if len(wa) < 6 or len(wb) < 6:
        return False
    overlap = len(wa & wb) / min(len(wa), len(wb))
    na, nb = set(a["n"]), set(b["n"])
    if na and nb:
        return overlap >= cfg["overlap"] and bool(na & nb)
    return overlap >= cfg["overlap_without_numbers"]


def find_duplicate(fp, state, kind="final", now=None):
    """Return the stored entry of the same kind that fp duplicates, or None."""
    now = now or datetime.now(timezone.utc)
    cfg = load_policy()["duplicate"]
    limit = timedelta(hours=cfg["window_hours"])
    for entry in reversed(state.get("fingerprints", [])):
        try:
            if entry.get("k") != kind or now - datetime.fromisoformat(entry["t"]) > limit:
                continue
            if similar(fp, entry, cfg):
                return entry
        except (KeyError, ValueError, TypeError):
            continue
    return None


def remember(state, fp, kind, title="", now=None):
    now = now or datetime.now(timezone.utc)
    entries = state.setdefault("fingerprints", [])
    entries.append({**fp, "k": kind, "t": now.isoformat(), "title": str(title)[:80]})
    limit = timedelta(hours=load_policy()["duplicate"]["window_hours"])
    entries[:] = [e for e in entries if _fresh(e, now, limit)][-MAX_FINGERPRINTS:]


def _fresh(entry, now, limit):
    try:
        return now - datetime.fromisoformat(entry["t"]) <= limit
    except (KeyError, ValueError, TypeError):
        return False
