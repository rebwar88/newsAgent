"""Temporary: does the real reader get stories from the new sites?"""
from concurrent.futures import ThreadPoolExecutor
import kurdish_sources as ks
ks.MAX_NEW_READS_PER_SITE = 6
NEW = {"Rudaw", "PUKMEDIA", "KDP.info", "KirkukNow", "Awene", "Gali Kurdistan", "Hawlati", "Peregraf", "Draw"}
def run(spec):
    checks = {}
    items, ok = ks._read_site(spec, set(), checks)
    rows = [f"RESULT {spec['name']} readable={ok} items={len(items)} aside={len(checks)}"]
    home = ks._read_html(spec["url"], spec["host"])
    links = list(dict.fromkeys(u for a in (home.select("a[href]") if home else []) if (u := ks._article_url(a["href"], spec))))
    for u in links[-2:]:
        page = ks._read_html(u, spec["host"])
        rows.append(f"OLDEST {u[-50:]} {page and ks._published_at(page, spec['host'])}")
    rows += [f"ITEM {spec['name']} | {i['source_published_at']} | {len(i['content'])} | {i['title'][:70]} | {i['content'][:60]!r} ... {i['content'][-50:]!r}" for i in items[:4]]
    if not items:
        home = ks._read_html(spec["url"], spec["host"])
        url = next((u for a in (home.select("a[href]") if home else []) if (u := ks._article_url(a["href"], spec))), None)
        page = url and ks._read_html(url, spec["host"])
        if page:
            rows.append(f"DIAG {spec['name']} {url} date={ks._published_at(page, spec['host'])}")
            import re
            for n in page.find_all(string=re.compile(r"20[12]\d"))[:8]:
                if n.parent.name not in ("script", "style"): rows.append(f"DIAG date-like {str(n).strip()[:80]!r} {n.parent.name} {n.parent.get('class')}")
            for m in page.select("meta[property*=time], meta[name*=date], time")[:5]: rows.append("DIAG meta " + str(m)[:160])
            for h in page.select("h1,h2")[:3]: rows.append(f"DIAG {h.name} {h.get('class')} {h.get_text(' ', strip=True)[:60]}")
            best = sorted(page.select("div,article,section"), key=lambda d: -sum(len(p.get_text()) for p in d.find_all("p", recursive=False)))[:2]
            for d in best: rows.append(f"DIAG box {d.name} {d.get('id')} {d.get('class')} p={len(d.find_all('p', recursive=False))} len={len(d.get_text())}")
    return rows
with ThreadPoolExecutor(8) as p:
    for rows in p.map(run, [s for s in ks.SITES if s["name"] in NEW]): print("\n".join("PROBE " + r for r in rows), flush=True)
