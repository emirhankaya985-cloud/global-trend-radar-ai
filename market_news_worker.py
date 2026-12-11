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

def scan(entry):
    symbol=entry["symbol"]
    rows=[]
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
    if db.q("SELECT 1 FROM radar_deliveries WHERE id=?",(k,)).fetchone(): return True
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
    if not raw or not os.getenv("DATABASE_URL"): raise RuntimeError("private configuration missing")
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
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for symbol,rows in pool.map(scan,entries):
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
        raise SystemExit(1)
