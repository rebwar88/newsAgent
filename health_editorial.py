"""Health editorial metadata; never infer evidence strength from publisher alone."""
import re

CATEGORIES = ("research", "clinical_trials", "medical_breakthroughs", "health_alerts",
              "healthy_lifestyle", "health_statistics", "medical_technology",
              "medical_education", "fact_check", "health_news")

def annotate(item):
    row = dict(item)
    title = str(row.get("title") or "")
    body = str(row.get("content") or "")
    material = (title + " " + body).lower()
    kind = row.get("health_category", "health_news")
    if kind not in CATEGORIES:
        kind = "health_news"
    if row.get("source_group") == "journals":
        kind = "research"
    if row.get("publication_type") == "clinical_trial":
        kind = "clinical_trials"
    preprint = bool(row.get("preprint")) or any(
        x in str(row.get("link", "")).lower() for x in ("medrxiv.org", "biorxiv.org"))
    retracted = bool(row.get("retracted"))
    row.update(category="health", health_category=kind,
               health_evidence="unassessed", health_preprint=preprint,
               health_retracted=retracted, review_status="pending",
               abstract_only=bool(row.get("abstract_only")),
               tags=list(dict.fromkeys([*(row.get("tags") or []), "health", kind])))
    if retracted:
        row["review_status"] = "blocked_retracted"
    return row

EDITORIAL_PROMPT = """Translate into clear Sorani Kurdish for a professional health newsroom.
Use only supplied source material. Preserve numbers, uncertainty and source attribution.
Distinguish association from causation, animal studies from human studies, and preprints
from peer-reviewed publications. Never invent sample size, institution, results or
limitations; explicitly mark missing information. Do not present experimental treatments
as proven or give personalized medical advice. Preserve original DOI and source URL.
For abstract-only material explicitly identify that limitation. Human editorial review
is required before public distribution."""
