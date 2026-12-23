"""Privacy-safe aggregate diagnostics for NewsAgent's collection pipeline."""
import re


def _label(value):
    value = re.sub(r"[\\r\\n\\t]+", " ", str(value or "unknown").strip())
    value = re.sub(r"\\s+", "_", value)
    return value[:80] or "unknown"


def _increment(bucket, key, amount=1):
    bucket[key] = bucket.get(key, 0) + amount


def record_collection(rows, collector, agent_key, collector_counts, source_counts):
    """Count collector output and public source labels; never retain article text or IDs."""
    rows = rows or []
    _increment(collector_counts, _label(collector), len(rows))
    for item in rows:
        if not isinstance(item, dict):
            continue
        source_type = _label(item.get("source_type"))
        source_name = _label(item.get("source_name") or item.get("source"))
        key = ":".join((_label(agent_key), source_type, source_name))
        _increment(source_counts, key)
    return len(rows)


def record_relevance(item, outcome, metrics):
    """Count editorial gate outcomes by agent/source using labels only."""
    agent = _label(item.get("agent_key"))
    source_type = _label(item.get("source_type"))
    source_name = _label(item.get("source_name") or item.get("source"))
    source = ":".join((agent, source_type, source_name))
    _increment(metrics.setdefault("outcomes", {}), outcome)
    _increment(metrics.setdefault("agents", {}).setdefault(agent, {}), outcome)
    _increment(metrics.setdefault("sources", {}).setdefault(source, {}), outcome)
