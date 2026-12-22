"""Live validation of the registry. Run on a networked runner; publishes nothing."""
import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from health_discovery import discover
from health_net import Fetcher

ROOT = Path(__file__).resolve().parent


def validate(source, fetch_factory=Fetcher):
    if source.get("role") == "enrichment":
        return {"url": source["url"], "result": "enrichment_only"}
    rows, method, errors = discover(source, fetch_factory())
    return {"url": source["url"], "group": source["group"], "result": "working" if rows else "failed",
            "method": method, "count": len(rows), "errors": errors,
            "sample": rows[0]["title"] if rows else None}


def apply(config, report, today):
    """Enable only sources that returned items; record what proved it."""
    results = {r["url"]: r for r in report}
    for source in config["sources"]:
        row = results.get(source["url"])
        if not row or row["result"] == "enrichment_only":
            continue
        ok = row["result"] == "working"
        source["enabled"] = ok
        source["verification"] = f"live_{row['method']}_{today}" if ok else f"failed_{today}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=ROOT / "health_sources.json")
    parser.add_argument("--report", type=Path, default=Path("health_validation.json"))
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text("utf-8"))
    with ThreadPoolExecutor(max_workers=4) as pool:
        report = list(pool.map(validate, config["sources"]))
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=1), "utf-8")
    counts = {}
    for row in report:
        counts[row["result"]] = counts.get(row["result"], 0) + 1
    print("HEALTH_VALIDATION", json.dumps(counts))
    if args.apply:
        apply(config, report, datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        args.config.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", "utf-8")


if __name__ == "__main__":
    main()
