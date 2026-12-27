import kurdish_sources as ks
s = next(x for x in ks.SITES if x["name"] == "Gali Kurdistan")
page = ks._read_html("https://gksat.tv/KU/Details/174213", "gksat.tv")
for n in page.select("span.news-date")[:1]:
    for r in list(n.parents)[:5]: print("PROBE", r.name, r.get("id"), r.get("class"), len(r.get_text(strip=True)), len(r.select("p")))
for r in page.select(".detail"): print("PROBE detail", len(r.get_text(strip=True)), [len(p.get_text(strip=True)) for p in r.select("p")], [c.name for c in r.children if c.name][:12], repr(r.get_text(" ", strip=True)[:120]))
print("PROBE body", [(len(p.get_text(strip=True)), p.parent.name, p.parent.get("class")) for p in page.select("p")][:15])
