"""Guard names, titles and months against known free machine translation errors.

The translator guesses a country for a bare "رئيس مجلس الوزراء": a statement about
the Iraqi prime minister and the British ambassador came back as "the British
prime minister". The country is added to the source text. Months are corrected
in the result, and only when the source names that month.

Words the translator is known to get wrong are listed in translation_grounding.json:
"source_terms" make a word clear before translation, "result_terms" replace a known
wrong result, only when the source has the word that was mistranslated.
"""
import json
import re
from pathlib import Path

RULES = json.loads(Path(__file__).with_name("translation_grounding.json").read_text(encoding="utf-8"))
NAMES = RULES["iraqi_prime_minister_names"]


def _compiled(rules):
    return [{key: value if key in ("use", "right", "note") else re.compile(value, re.I)
             for key, value in rule.items()} for rule in rules]


SOURCE_TERMS = _compiled(RULES["source_terms"])
RESULT_TERMS = _compiled(RULES["result_terms"])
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
    for rule in SOURCE_TERMS:
        if ("with" not in rule or rule["with"].search(text)) and not (
                "unless" in rule and rule["unless"].search(text)):
            text = rule["find"].sub(rule["use"], text)
    return text


def correct_terms(source, translated):
    """Replace known wrong results, only where the source has the mistranslated word."""
    for rule in RESULT_TERMS:
        if rule["source"].search(source) and not ("unless" in rule and rule["unless"].search(source)):
            translated = rule["wrong"].sub(rule["right"], translated)
    return translated


def restore_months(source, translated):
    """December comes back as January, "27 January" as "27 of 1", "15 November" as "the 15th of this month"."""
    if DECEMBER.search(source) and not JANUARY.search(source):
        translated = translated.replace("کانوونی دووەم", "کانوونی یەکەم")
    if JANUARY.search(source):
        translated = re.sub(r"(?<=[0-9٠-٩]ی )[1١](?![\w./:%])", "کانوونی دووەم", translated)
    if NOVEMBER.search(source) and not THIS_MONTH.search(source):
        translated = re.sub(r"(?<=[0-9٠-٩]ی )ئەم مانگە", "تشرینی دووەم", translated)
    return translated
