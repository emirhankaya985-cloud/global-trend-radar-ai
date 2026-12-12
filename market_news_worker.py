"""Hourly private market monitoring; no paid API, no LLM, no public watchlist."""
import os, json, re, hashlib, datetime as dt, concurrent.futures
from urllib.request import Request, urlopen
from urllib.parse import urlencode, urlsplit
from radar import Store, parse_feed, stamp, topic, canonical, digest, UTC

IMPORTANT=re.compile(r'\b(earnings|quarterly results|acqui(?:res|sition)|merger|contract|guidance|investigation|lawsuit|downgrade|upgrade|recall|approval|bankruptcy|rate decision|production halt)\b',re.I)
def read(url,headers=None):
    with urlopen(Request(url,headers=headers or {"User-Agent":"PrivateMarketRadar/1.0"}),timeout=12) as f:
        data=f.read(2000001)
        if len(data)>2000000: raise ValueError("response limit")
        return data

def sec_index():
    # EDGAR public API; a contact-bearing User-Agent must be configured by operator.
    agent=os.getenv("SEC_USER_AGENT","")
    if not agent or "@" not in agent: return {},None
    headers={"User-Agent":agent,"Accept":"application/json"}
    try:
        data=json.loads(read("https://www.sec.gov/files/company_tickers.json",headers))
        return {v["ticker"].upper():v for v in data.values()},headers
    except Exception: return {},None

def sec_rows(entry,index,headers):
    if not headers: return []
    match=index.get(entry.get("sec_symbol",entry["symbol"]).upper())
    if not match: return []
    cik=int(match["cik_str"])
    data=json.loads(read(f"https://data.sec.gov/submissions/CIK{cik:010d}.json",headers))
    recent=data["filings"]["recent"]
    rows=[]
    for i,form in enumerate(recent["form"][:40]):
        if form not in {"8-K","6-K","10-Q","10-K","20-F","40-F","S-1","F-1","8-K/A","6-K/A"}: continue
        accession=recent["accessionNumber"][i]
        document=recent["primaryDocument"][i]
        if not re.fullmatch(r"[a-zA-Z0-9._-]+",document): continue
        p=recent["acceptanceDateTime"][i]
        if not p or not p.endswith("Z"): continue
        published=dt.datetime.fromisoformat(p.replace("Z","+00:00")).isoformat(timespec="seconds")
        url=f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-','')}/{document}"
        title=f'{data["name"]} – Form {form} ({accession})'
        rows.append(dict(title=title,url=url,published_at=published,first_seen=stamp(),source="market_news",category="finans",topic=topic(title),signal=None))
    return rows

# Generic market aliases, not a personal watchlist.
ALIASES={"BRENT":"BZ=F","GOLD":"GC=F","KOSPI":"^KS11","VSXY":"VSCO"}
PUBLISHERS=("finance.yahoo.com","reuters.com","apnews.com","cnbc.com","marketwatch.com","investing.com","businesswire.com","globenewswire.com","prnewswire.com","bloomberg.com","ft.com","wsj.com","aa.com.tr","bloomberght.com")
def trusted(url):
    host=(urlsplit(url).hostname or "").lower()
    return any(host==d or host.endswith("."+d) for d in PUBLISHERS)

def relevant(title,entry):
    name=entry["name"].casefold()
    title=title.casefold()
    words=re.findall(r"\w+",name)
    distinctive=[w for w in words if len(w)>=4 and w not in {"south","korea","crude","spot","gram","energy","secret","networks","beverage"}]
    symbol=entry["symbol"]
    return (len(symbol)>=3 and bool(re.search(r"\b"+re.escape(symbol.casefold())+r"\b",title))) or name in title or any(re.search(r"\b"+re.escape(w)+r"\b",title) for w in distinctive)

def verified_bing(entry,source):
    from urllib.parse import parse_qs
    from html.parser import HTMLParser
    from radar import OPENER,dateval
    class Metadata(HTMLParser):
        def __init__(self):
            super().__init__();self.meta={}
        def handle_starttag(self,tag,attrs):
            if tag=="meta":
                a=dict(attrs);k=a.get("property") or a.get("name")
                if k and a.get("content"): self.meta[k.lower()]=a["content"]
    query='"'+entry["name"].replace('"','')+'"'
    if entry["symbol"] not in query and len(entry["symbol"])>=3:
        query+=" OR "+entry["symbol"]
    feed="https://www.bing.com/news/search?"+urlencode({"q":query,"format":"rss"})
    found=parse_feed(read(feed),source)
    rows=[]
    for x in found[:10]:
        u=x["url"]; host=urlsplit(u).hostname or ""
        if host=="www.bing.com" or host=="bing.com":
            u=canonical(parse_qs(urlsplit(u).query).get("url",[""])[0])
        if not u or urlsplit(u).scheme!="https" or not trusted(u) or not relevant(x["title"],entry): continue
        try:
            # No redirects, no article body retained, only publisher metadata.
            with OPENER.open(Request(u,headers={"User-Agent":"PrivateMarketRadar/1.0"}),timeout=7) as response:
                parser=Metadata();parser.feed(response.read(600000).decode("utf-8","replace"))
            meta=parser.meta
            p=dateval(meta.get("article:published_time") or meta.get("datepublished") or meta.get("pubdate"))
            title=meta.get("og:title")
            if not p or not title or not relevant(title,entry): continue
            rows.append(dict(x,title=title,url=u,published_at=p,topic=topic(title)))
        except Exception: continue
        if len(rows)>=3: break
    return rows

def scan(entry,index=None,headers=None):
    symbol=entry["symbol"]
    rows=[]; status={}
    source={"id":"market_news","category":"finans"}
    if headers and index and entry.get("sec_symbol",ALIASES.get(symbol,symbol)).upper() in index:
        try:
            rows.extend(sec_rows(dict(entry,sec_symbol=entry.get("sec_symbol",ALIASES.get(symbol,symbol))),index,headers))
            status["sec"]="ok"
        except Exception: status["sec"]="error"
    for url in entry.get("official_feeds",[]):
        if urlsplit(url).scheme!="https": continue
        try:
            got=parse_feed(read(url),source)
            rows.extend(x for x in got if relevant(x["title"],entry))
            status["official"]="ok"
        except Exception: status.setdefault("official","error")
    ticker=entry.get("yahoo_symbol",ALIASES.get(symbol,symbol))
    try:
        url="https://feeds.finance.yahoo.com/rss/2.0/headline?"+urlencode({"s":ticker,"region":"US","lang":"en-US"})
        body=read(url)
        got=parse_feed(body,source)
        matched=[x for x in got if relevant(x["title"],entry)]
        # Do not persist opaque aggregator URLs or mismatched tickers.
        rows.extend(x for x in matched if trusted(x["url"]) and (urlsplit(x["url"]).hostname or "").endswith("finance.yahoo.com"))
        status["yahoo"]="matched" if matched else "empty_or_unrelated"
    except Exception: status["yahoo"]="error"
    # Google News is discovery only; its opaque redirect is not a publisher URL.
    # Query both name and ticker, but never store or log unverified candidates.
    try:
        name=entry["name"]
        query='"'+name.replace('"','')+'" when:1d'
        url="https://news.google.com/rss/search?"+urlencode({"q":query,"hl":"en-US","gl":"US","ceid":"US:en"})
        got=parse_feed(read(url),source)
        status["discovery"]="matched" if any(relevant(x["title"],entry) for x in got) else "empty"
    except Exception: status["discovery"]="error"
    if not rows:
        try:
            fallback=verified_bing(entry,source)
            rows.extend(fallback)
            status["bing_verified"]="matched" if fallback else "empty"
        except Exception: status["bing_verified"]="error"
    return symbol,rows,status

def calendar(events):
    """Only explicitly verified dates from official sources; deterministic event IDs."""
    if not events: return 0
    cid=os.getenv("MARKET_CALENDAR_ID")
    client=os.getenv("GOOGLE_CALENDAR_CLIENT_ID")
    secret=os.getenv("GOOGLE_CALENDAR_CLIENT_SECRET")
    refresh=os.getenv("GOOGLE_CALENDAR_REFRESH_TOKEN")
    if not all((cid,client,secret,refresh)): raise RuntimeError("calendar credentials missing")
    from urllib.parse import quote
    from urllib.error import HTTPError
    req=Request("https://oauth2.googleapis.com/token",data=urlencode({"client_id":client,"client_secret":secret,"refresh_token":refresh,"grant_type":"refresh_token"}).encode(),method="POST")
    with urlopen(req,timeout=12) as f: access=json.loads(f.read(65536))["access_token"]
    n=0
    for e in events:
        if not e.get("verified") or not canonical(e.get("url","")): continue
        day=dt.date.fromisoformat(e["date"])
        if day<dt.datetime.now(UTC).date(): continue
        key=hashlib.sha256((e["symbol"]+"|"+e["title"]+"|"+str(day)).encode()).hexdigest()
        body={"id":key,"summary":e["symbol"]+" – "+e["title"],"description":e["url"],"start":{"date":str(day)},"end":{"date":str(day+dt.timedelta(days=1))}}
        req=Request("https://www.googleapis.com/calendar/v3/calendars/"+quote(cid,safe="")+"/events",data=json.dumps(body).encode(),headers={"Authorization":"Bearer "+access,"Content-Type":"application/json"},method="POST")
        try:
            with urlopen(req,timeout=12) as f: result=json.loads(f.read(65536))
            if result.get("id")==key: n+=1
        except HTTPError as ex:
            if ex.code!=409: raise RuntimeError("calendar write failed") from None
    return n

def main():
    raw=os.getenv("MARKET_WATCHLIST_JSON")
    if not raw: raise RuntimeError("MARKET_WATCHLIST_JSON missing")
    if not os.getenv("DATABASE_URL"): raise RuntimeError("DATABASE_URL missing")
    config=json.loads(raw)
    entries=config["watchlist"]
    if not entries or len(entries)>500: raise ValueError("invalid watchlist")
    db=Store(os.environ["DATABASE_URL"])
    try:
        if tuple(db.q("SELECT current_user,current_database()").fetchone())!=("radar_app","trend_radar"): raise RuntimeError("unexpected database identity")
        if db.q("SELECT pg_database_size(current_database())").fetchone()[0]>=700*1024*1024: raise RuntimeError("database budget limit")
        if db.q("SELECT COUNT(*) FROM radar_items").fetchone()[0]>=150000: raise RuntimeError("item budget limit")
        now=dt.datetime.now(UTC); cutoff=now-dt.timedelta(hours=24)
        added=failures=matched_symbols=0
        coverage={}
        discovered=0
        index,headers=sec_index()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for symbol,rows,status in pool.map(lambda entry: scan(entry,index,headers),entries):
                for provider,result in status.items():
                    key=provider+":"+result
                    coverage[key]=coverage.get(key,0)+1
                if not any(v in {"ok","matched","empty","empty_or_unrelated"} for v in status.values()): failures+=1
                if rows: matched_symbols+=1
                if status.get("discovery")=="matched": discovered+=1
                for row in rows:
                    p=row["published_at"]
                    if not p or not cutoff<=dt.datetime.fromisoformat(p)<=now: continue
                    u=row["url"]; t=topic(row["title"])
                    if db.q("SELECT 1 FROM radar_items WHERE url=? OR (source=? AND topic=? AND first_seen>=?) LIMIT 1",(u,"market_news",t,cutoff.isoformat())).fetchone(): continue
                    row.update(id=hashlib.md5(("market_news|"+u).encode()).hexdigest(),source="market_news",category="finans",topic=t,signal=None)
                    if db.add(row):
                        added+=1;db.c.commit()
        print(json.dumps({"configured":len(entries),"all_sources_failed":failures,"publisher_or_official_rows":matched_symbols,"discovery_matched":discovered,"inserted":added,"coverage":coverage,"sec_enabled":bool(headers)}))
        print(json.dumps({"calendar_created":calendar(config.get("verified_events",[]))}))
        if failures: raise RuntimeError("one or more symbols have no reachable source")
    finally: db.close()

if __name__=="__main__":
    try: main()
    except Exception as exc:
        print("Market radar failed:",type(exc).__name__)
        if isinstance(exc,RuntimeError) and str(exc) in {"MARKET_WATCHLIST_JSON missing","DATABASE_URL missing","calendar credentials missing","one or more symbols have no reachable source","unexpected database identity"}: print(str(exc))
        raise SystemExit(1)
