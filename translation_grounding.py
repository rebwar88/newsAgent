"""Guard names, titles and months against known free machine translation errors.

The translator guesses a country for a bare "رئيس مجلس الوزراء": a statement about
the Iraqi prime minister and the British ambassador came back as "the British
prime minister". The country is added to the source text. Months are corrected
in the result, and only when the source names that month.
"""
import json
import re
from pathlib import Path

NAMES = json.loads(Path(__file__).with_name("translation_grounding.json").read_text(encoding="utf-8"))[
    "iraqi_prime_minister_names"]
TITLE = r"(رئيس\s+(?:مجلس\s+)?الوزراء)"
NAMED = re.compile(TITLE + r"(?=[،,]?\s+(?:السيد\s+|الأستاذ\s+)?(?:" + "|".join(map(re.escape, NAMES)) + r")\b)")
# "الكويتي" or "وزير الخارجية القطري" after the title means another country's prime minister.
FOREIGN = r"(?:ال\w+ي\b|الأسبق|السابق|وزير\b|في\s|ل?دولة\b|بدولة\b|لجمهورية\b|بجمهورية\b|لمملكة\b|ب?المملكة\b)"
BARE = re.compile(TITLE + r"\b(?!\s+" + FOREIGN + ")")
DECEMBER = re.compile(r"كانون\s+ال[أا]ول|ديسمبر|دجنبر|دسامبر|\bDec(?:ember)?\b", re.I)
JANUARY = re.compile(r"كانون\s+الثاني|يناير|ژانویه|\bJan(?:uary)?\b", re.I)
NOVEMBER = re.compile(r"تشرين\s+الثاني|نوفمبر|نوامبر|\bNov(?:ember)?\b", re.I)
THIS_MONTH = re.compile(r"هذا الشهر|الشهر الجاري|الشهر الحالي|این ماه|ماه جاری|this month", re.I)


def ground(text, item=None):
    text = NAMED.sub(r"\1 العراقي", str(text or ""))
    if (item or {}).get("government_region") == "Iraq":
        text = BARE.sub(r"\1 العراقي", text)
    return text


def restore_months(source, translated):
    """December comes back as January, and "15 November" as "the 15th of this month"."""
    if DECEMBER.search(source) and not JANUARY.search(source):
        translated = translated.replace("کانوونی دووەم", "کانوونی یەکەم")
    if NOVEMBER.search(source) and not THIS_MONTH.search(source):
        translated = re.sub(r"(?<=[0-9٠-٩]ی )ئەم مانگە", "تشرینی دووەم", translated)
    return translated
