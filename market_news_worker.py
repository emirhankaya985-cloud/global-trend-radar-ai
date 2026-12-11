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

def scan(entry,index=None,headers=None):
    symbol=entry["symbol"]
    rows=[]
    try: rows.extend(sec_rows(entry,index or {},headers))
    except Exception: pass
    # Only explicitly configured official publisher RSS feeds are accepted.
    for url in entry.get("official_feeds",[]):
        if urlsplit(url).scheme!="https": continue
        try:
            source={"id":"market_news","category":"finans"}
            rows.extend(parse_feed(read(url),source))
        except Exception:
            pass
    return symbol,rows

def notify_ntfy(db,message,key):
    name=os.getenv("NTFY_TOPIC","")
    token=os.getenv("NTFY_TOKEN","")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,128}",name) or not token:
        return False
    k=digest(key+"ntfy")
    previous=db.q("SELECT status FROM radar_deliveries WHERE id=?",(k,)).fetchone()
    if previous: return previous[0]=="sent"
    db.q("INSERT INTO radar_deliveries VALUES (?,?,?,?,?) ON CONFLICT DO NOTHING",(k,"ntfy",stamp(),"pending",None))
    db.c.commit()
    status="unverified"; receipt=None
    try:
        req=Request("https://ntfy.sh/"+name,data=message.encode()[:3500],headers={"Authorization":"Bearer "+token,"Content-Type":"text/plain; charset=utf-8"},method="POST")
        with urlopen(req,timeout=12) as f: receipt=json.loads(f.read(65536)).get("id")
        if receipt: status="sent"
    except Exception: pass
    db.q("UPDATE radar_deliveries SET status=?,receipt=? WHERE id=?",(status,receipt,k));db.c.commit()
    return status=="sent"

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
        added=alerts=failures=0
        index,headers=sec_index()
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            for symbol,rows in pool.map(lambda entry: scan(entry,index,headers),entries):
                if not rows: failures+=1
                for row in rows:
                    p=row["published_at"]
                    if not p or not cutoff<=dt.datetime.fromisoformat(p)<=now: continue
                    u=row["url"]; t=topic(row["title"])
                    if db.q("SELECT 1 FROM radar_items WHERE url=? OR (source=? AND topic=? AND first_seen>=?) LIMIT 1",(u,"market_news",t,cutoff.isoformat())).fetchone(): continue
                    row.update(id=hashlib.md5(("market_news|"+u).encode()).hexdigest(),source="market_news",category="finans",topic=t,signal=None)
                    if db.add(row):
                        added+=1;db.c.commit()
                        if IMPORTANT.search(row["title"]):
                            if notify_ntfy(db,"Finans radarı | "+symbol+"\nResmî kaynak başlığı: "+row["title"]+"\nYayın: "+p+"\nOlası etkisi ayrıca incelenmeli.\n"+u,"market:"+row["id"]): alerts+=1
        print(json.dumps({"configured":len(entries),"no_items_or_feed_error":failures,"inserted":added,"ntfy_confirmed":alerts}))
        print(json.dumps({"calendar_created":calendar(config.get("verified_events",[]))}))
        if failures==len(entries): raise RuntimeError("no usable feed results")
    finally: db.close()

if __name__=="__main__":
    try: main()
    except Exception as exc:
        print("Market radar failed:",type(exc).__name__)
        if isinstance(exc,RuntimeError) and str(exc) in {"MARKET_WATCHLIST_JSON missing","DATABASE_URL missing","calendar credentials missing","no usable feed results","unexpected database identity"}: print(str(exc))
        raise SystemExit(1)
