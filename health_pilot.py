"""Read-only pilot: validate sources, then draft at most three real abstracts."""
import json
import os
from pathlib import Path
from health_discovery import discover
from health_net import Fetcher
from health_translate import translate, translatable, QuotaExceeded

def main():
    cfg = json.loads(Path("health_sources.json").read_text("utf-8"))
    key = os.getenv("HEALTH_GEMINI_API_KEY")
    report = {"attempts": [], "drafts": [], "key_available": bool(key)}
    if key:
        for source in cfg["sources"]:
            if not source.get("enabled") or not any(m in source.get("methods", []) for m in ("pubmed", "europe_pmc")):
                continue
            rows, method, errors = discover(source, Fetcher())
            for row in rows:
                if not translatable(row):
                    continue
                try:
                    draft, result = translate(row, key)
                except QuotaExceeded:
                    report["attempts"].append({"status": "quota"})
                    break
                report["attempts"].append({"source": source["url"], "method": method, "status": "drafted" if draft else result})
                if draft:
                    report["drafts"].append({"source": row["link"], "draft": draft, "flags": result})
                break
            if len(report["attempts"]) >= 3 or any(a["status"] == "quota" for a in report["attempts"]):
                break
    Path("health_pilot_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    print("HEALTH_PILOT", json.dumps({"key_available": bool(key), "attempts": len(report["attempts"]), "drafts": len(report["drafts"]), "statuses": [a["status"] for a in report["attempts"]]}))

if __name__ == "__main__":
    main()
