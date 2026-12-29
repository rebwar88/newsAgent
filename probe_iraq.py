import re, requests, feedparser, calendar
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse, unquote
from bs4 import BeautifulSoup
import kurdish_sources as ks
WEB="""ina.iq ninanews.com shafaq.com/ar www.alsumaria.tv baghdadtoday.news almadapaper.net www.azzaman.com alsabaah.iq newsabah.com kitabat.com
mustaqila.com almasalah.com www.sotaliraq.com www.alghadpress.com burathanews.com/arabic hathalyoum.net www.alforatnews.iq www.iraqinews.com www.iraq-businessnews.com www.iraqoilreport.com
imn.iq www.alsharqiya.com/ar nasiriyah.org/ar www.faceiraq.org aliraqnews.com aladalanews.net www.iraqicp.com non14.net 964media.com www.almirbad.com
www.dijlah.tv www.utviraq.net www.alrasheedmedia.com alrabiaa.tv www.alahad.iq www.alahad.tv aletejahtv.com aletejahtv.iq www.afaq.tv www.alayyam.iq
alaalem.com al-aalem.com daraj.media www.almashriqnews.com almashriq.iq addustor.com www.daraddustour.com tareeqashaab.com www.tareeqashaab.com www.yaqein.net yaqein.net
www.alhurra.com/iraq www.iraqhurr.org iraqobserver.net www.iraqakhbar.com www.iraqpressagency.com www.mawazin.net mawazin.net almaalomah.me www.almaalomah.me almutalee.com
ultrairaq.ultrasawt.com www.nasnews.com nasnews.com earthiq.news www.earthiq.news www.alaraby.co.uk zagrosnews.net zagros.tv www.zagrosnews.net kirkuknow.com
turkmeneli.tv www.iraqiyanews.com alalamalarabi.com www.bgdad-today.com baghdad-times.net www.wa3ad.org rojnews.news www.alwaght.net ur-news.net iraqi24.com
www.almawqef.com www.alnoornews.net alnaeem.tv www.alnaeemtv.com imamhussain.org alkafeel.net www.alfallujah.tv alfallujah.tv www.nenosplace.net www.ishtartv.com
jummar.media www.almanassa.iq iraqtoday.com www.iraqtoday.com thebaghdadpost.com alnajafnews.net alssaa.com basnews.com/ar www.rudawarabia.net www.kurdistan24.net/ar 1news-iq.net www.1news-iq.net
alhashed.gov.iq al-hashed.gov.iq iq-t.com cmc.iq www.dananernews.com iraqeconomy.org eqtisadiraq.com www.alaqtsadnews.com economy-news.net www.economy-news.net""".split()
TG="""INA_iq iraqinewsagency ina_iraq INAIRAQ inanewsiq ninanews ninaagency shafaqnews ShafaqNewsAr shafaq_news shafaqnewsar alsumariatv Alsumaria alsumarianews almadapaper almadanews almada_paper almadapapernet azzamannews azzaman alsabaahiq alsabaah alsabahnews
alsharqiyatv alsharqiyanews AlSharqiya sharqiyanews alsharqiya_news DijlahTv dijlahtv Dijlah_tv alrabiaatv alrabiaa_tv AlrabiaTV alforatnews alforat alforattv AlahadTV alahadtv alahad_tv aletejahtv aletejah alaliraqia iraqiyanews aliraqianews iraqianews IraqiaNews
almirbad almirbadradio mirbadradio mawazinnews mawazin mawazin_news almaalomah almaalomaah almaalomanews nasnews nasnewsiq NASNEWS earthiq ultrairaq UltraIraq almasalah almasalahnews almutalee kirkuknow zagrostv ZagrosTVArabic zagrosnews alrasheedtv alrasheedmedia baghdadtoday1 iraq_observer iraqobserver aaliraqnews alaraby_ar alarabyaljadeed alaraby_aljadeed AlarabyAljadeed alaraby alarabynews alaraby_iq
altaghier iraqpress economynews_iq economynewsiq Economy_News alghadpress alghad_press burathanews non14net iraqinews iraqinewscom UtvIraq fallujahtv alfallujahtv afaqtv afaq_tv jummarmedia jummar964 turkmenelitv kitabat sotaliraq nabdaliraq iraqnow INSnews""".split()
UA=ks.HEADERS; now=datetime.now(timezone.utc)
def shape(p):
    out=[]
    for s in unquote(p).strip("/").split("/"):
        if re.fullmatch(r"\d+",s): out.append("D")
        elif re.search(r"\d{4,}",s): out.append("SD")
        elif s.count("-")>=3: out.append("S")
        else: out.append(s[:18])
    return "/".join(out)
found={}
def web(d):
    u="https://"+d+("" if "/" in d else "/"); h=urlparse(u).hostname.removeprefix("www.")
    try:
        try: r=requests.get(u,headers=UA,timeout=(6,15)); code=r.status_code; size=len(r.content); final=r.url
        except Exception as x: return f"WEB|{d}|ERR {type(x).__name__}"
        s=ks._read_html(u,h)
        tg=[]
        if s:
            for a in s.select("a[href*='t.me/']"):
                m=re.search(r"t\.me/(?:s/)?([A-Za-z]\w{3,})",a["href"])
                if m and m[1] not in ("share","joinchat") : tg.append(m[1])
        tg=list(dict.fromkeys(tg)); found.update({t:d for t in tg})
        title=(s.title.get_text(strip=True)[:60] if s and s.title else "")
        feeds=[]
        if s:
            for l in s.select("link[type='application/rss+xml']")[:3]: feeds.append(urljoin(u,l.get("href","")))
            for x in ([] if feeds else ["feed/","rss","rss.xml"]): feeds.append(urljoin("https://"+urlparse(u).hostname+"/",x))
        fr=[]
        for f in feeds[:4]:
            if "comments" in f: continue
            try:
                p=urlparse(f)
                if not ks._robots_allowed(p.hostname,p.path): fr.append((f,"robots")); continue
                q=requests.get(f,headers=UA,timeout=(5,12)); k=feedparser.parse(q.content).entries
                if k:
                    n=sum(1 for e in k if e.get("published_parsed") and (now-datetime.fromtimestamp(calendar.timegm(e.published_parsed),timezone.utc)).total_seconds()<86400)
                    fr.append((f,len(k),"24h",n,k[0].get("title","")[:50],k[0].get("published","")[:25]))
            except Exception: pass
        arts=[]
        if s:
            g=defaultdict(list)
            for a in s.select("a[href]"):
                l=urljoin(u,a["href"])
                if ks._host_matches(l,h):
                    p=urlparse(l); q=p.path+("?"+p.query if p.query and re.search(r"\d{3,}",p.query) else "")
                    if q not in g[shape(p.path)]: g[shape(p.path)].append(q)
            top=sorted([(k,v) for k,v in g.items() if re.search(r"(^|/)(S|SD|D)(/|$)",k) or any("?" in x for x in v)],key=lambda x:-len(x[1]))[:3]
            for k,v in top:
                one=[]
                for p in v[:2]:
                    a=ks._read_html(urljoin(u,p),h); d_=ks._published_at(a,h) if a else None; t=ks._article_text(a,strict=True,host=h) if a else None
                    one.append((unquote(p)[:90],str(d_)[:16],len(t[1]) if t else 0))
                arts.append((k,len(v),one))
        return f"WEB|{d}|{code}|{size}|read={bool(s)}|{final[:50]}|{title}|tg={tg}|rss={fr}|{arts}"
    except Exception as x: return f"WEB|{d}|ERR2 {type(x).__name__} {x}"[:200]
def tgr(c):
    try:
        r=requests.get("https://t.me/s/"+c,headers=UA,timeout=(5,12)); s=BeautifulSoup(r.content,"html.parser")
        t=[x.get("datetime") for x in s.select(".tgme_widget_message_date time[datetime]")]
        if not t: return f"TG|{c}|none|{found.get(c,'')}"
        title=s.select_one(".tgme_channel_info_header_title"); subs=s.select_one(".tgme_channel_info_counter .counter_value"); desc=s.select_one(".tgme_channel_info_description")
        n=sum(1 for x in t if (now-datetime.fromisoformat(x)).total_seconds()<86400); x=s.select(".tgme_widget_message_text")
        return f"TG|{c}|site={found.get(c,'-')}|last={t[-1][:16]}|24h={n}/{len(t)}|{title.get_text(strip=True) if title else ''}|{subs.get_text() if subs else ''}|v={bool(s.select_one('.verified-icon'))}|{desc.get_text(' ',strip=True)[:90] if desc else ''}|{x[-1].get_text(' ',strip=True)[:70] if x else ''}"
    except Exception as x: return f"TG|{c}|ERR"
with ThreadPoolExecutor(24) as p:
    for line in p.map(web,dict.fromkeys(WEB)): print("@@"+line.replace("\n"," "),flush=True)
    for line in p.map(tgr,dict.fromkeys(list(found)+TG)): print("@@"+line.replace("\n"," "),flush=True)
