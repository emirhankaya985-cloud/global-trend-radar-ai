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
    if not agent:
        # A published repository-owner contact is usable; never guess a private email.
        owner=os.getenv("GITHUB_REPOSITORY_OWNER","")
        if re.fullmatch(r"[A-Za-z0-9-]+",owner):
            try:
                profile=json.loads(read("https://api.github.com/users/"+owner,{"User-Agent":"GlobalTrendRadar","Accept":"application/vnd.github+json"}))
                email=profile.get("email")
                if email and "@" in email and not email.endswith("users.noreply.github.com"):
                    agent="Global Trend Radar "+email
            except Exception: pass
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
    return rows, data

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

def bing_feed(query,market):
    import time
    from urllib.error import HTTPError,URLError
    from urllib.parse import urljoin
    from urllib.request import build_opener,HTTPRedirectHandler
    from defusedxml import ElementTree as ET
    class BingRedirect(HTTPRedirectHandler):
        max_redirections=3
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            dest=urlsplit(urljoin(req.full_url,newurl))
            # Follow normal HTTPS RSS endpoint redirects only; never consent or login pages.
            if dest.scheme!="https" or dest.hostname not in {"bing.com","www.bing.com"} or dest.path.rstrip("/")!="/news/search" or dest.username or dest.password or dest.port not in (None,443):
                return None
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    opener=build_opener(BingRedirect())
    url="https://www.bing.com/news/search?"+urlencode({"q":query,"format":"rss","setmkt":market,"setlang":market.split("-")[0]})
    headers={"User-Agent":"PrivateMarketRadar/1.0","Accept":"application/rss+xml, application/xml, text/xml","Accept-Language":market}
    for attempt in range(2):
        try:
            with opener.open(Request(url,headers=headers),timeout=10) as response:
                body=response.read(2000001)
            if len(body)>2000000: raise ValueError("oversize")
            root=ET.fromstring(body)
            if root.tag.rsplit("}",1)[-1].lower()!="rss" or root.find("channel") is None:
                raise ValueError("not RSS")
            return body
        except HTTPError as exc:
            if exc.code not in (500,502,503,504) or attempt: raise
        except (TimeoutError,URLError):
            if attempt: raise
        time.sleep(1)
    raise RuntimeError("unreachable")

def bing_publisher_url(url):
    from urllib.parse import parse_qs
    host=(urlsplit(url).hostname or "").lower()
    if host=="bing.com" or host.endswith(".bing.com"):
        url=parse_qs(urlsplit(url).query).get("url",[""])[0]
    url=canonical(url)
    if not url or urlsplit(url).scheme!="https" or not trusted(url): return None
    return url

def verified_bing(entry,source):
    from html.parser import HTMLParser
    from urllib.error import HTTPError
    from radar import OPENER,dateval
    class Metadata(HTMLParser):
        def __init__(self):
            super().__init__();self.meta={};self.ld=[];self.capture=False
        def handle_starttag(self,tag,attrs):
            a=dict(attrs)
            if tag=="meta":
                k=a.get("property") or a.get("name") or a.get("itemprop")
                if k and a.get("content"): self.meta[k.lower()]=a["content"]
            elif tag=="script" and a.get("type")=="application/ld+json":
                self.capture=True;self.ld.append("")
        def handle_data(self,data):
            if self.capture: self.ld[-1]+=data
        def handle_endtag(self,tag):
            if tag=="script": self.capture=False
    def objects(obj):
        if isinstance(obj,list):
            for x in obj: yield from objects(x)
        elif isinstance(obj,dict):
            yield obj
            if "@graph" in obj: yield from objects(obj["@graph"])
    name=entry["name"].replace('"','')
    market="tr-TR" if any(x in name.casefold() for x in ("altın","türkiye","turkish lira")) else "en-US"
    query='"'+name+'"'
    symbol=ALIASES.get(entry["symbol"],entry["symbol"])
    if re.fullmatch(r"[A-Z]{3,6}",symbol) and symbol.casefold() not in name.casefold():
        query+=" OR ("+symbol+" stock)"
    try:
        found=parse_feed(bing_feed(query,market),source)
        if not found and query!=name:
            found=parse_feed(bing_feed(name,market),source)
    except HTTPError as exc:
        return [],"http_"+str(exc.code)
    except Exception as exc:
        return [],"feed_"+type(exc).__name__
    if not found: return [],"rss_empty"
    now=dt.datetime.now(UTC); cutoff=now-dt.timedelta(hours=24)
    candidates=0;rows=[];seen=set()
    for x in found[:20]:
        u=bing_publisher_url(x["url"])
        if not u or u in seen or not relevant(x["title"],entry): continue
        p=x["published_at"]
        if p and not cutoff<=dt.datetime.fromisoformat(p)<=now: continue
        seen.add(u);candidates+=1
        try:
            with OPENER.open(Request(u,headers={"User-Agent":"PrivateMarketRadar/1.0","Accept":"text/html"}),timeout=7) as response:
                parser=Metadata();parser.feed(response.read(600000).decode("utf-8","replace"))
            meta=parser.meta
            p=dateval(meta.get("article:published_time") or meta.get("datepublished") or meta.get("pubdate"))
            title=meta.get("og:title")
            for block in parser.ld:
                try: data=json.loads(block)
                except ValueError: continue
                for item in objects(data):
                    kind=item.get("@type",[])
                    if isinstance(kind,str): kind=[kind]
                    if not any(k in ("NewsArticle","Article","ReportageNewsArticle","BlogPosting") for k in kind): continue
                    p=p or dateval(item.get("datePublished"))
                    title=title or item.get("headline")
            if not p or not isinstance(title,str) or not relevant(title,entry): continue
            if not cutoff<=dt.datetime.fromisoformat(p)<=now: continue
            rows.append(dict(x,title=title,url=u,published_at=p,topic=topic(title)))
        except Exception: continue
        if len(rows)>=3 or candidates>=5: break
    return rows,("verified" if rows else "rss_ok_no_verified_article")

EVENT_HEADLINE=re.compile(r"\b(to report|to announce|to release|will report|will announce|will release|to hold|to host|will hold|will host|schedules?|sets date for)\b",re.I)
EVENT_KIND=re.compile(r"\b(earnings|financial results|quarter(?:ly)? results|annual meeting|investor day|capital markets day|monthly sales|monthly revenue)\b",re.I)
EVENT_DATE=re.compile(r"\b(January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+(\d{1,2})(?:,?\s+(\d{4}))\b",re.I)

def discover_events(entry,official_rows):
    """Use only explicitly dated future events in the configured issuer's own feed."""
    out=[]
    now=dt.datetime.now(UTC).date()
    for row in official_rows:
        title=row["title"]
        if not EVENT_HEADLINE.search(title) or not EVENT_KIND.search(title): continue
        if not relevant(title,entry): continue
        dates=EVENT_DATE.findall(title)
        if len(dates)!=1: continue
        month,day,year=dates[0]
        try:
            d=dt.datetime.strptime(month[:3].title()+" "+day+" "+year,"%b %d %Y").date()
        except ValueError: continue
        if not now<=d<=now+dt.timedelta(days=365): continue
        out.append({"symbol":entry["symbol"],"date":d.isoformat(),"title":title,"url":row["url"],"verified":True})
    return out

# Fallbacks for obsolete feed URLs; public source registry, not a watchlist.
FEED_REPLACEMENTS={
    "https://images.apple.com/pr/feeds/pr.rss":["https://www.apple.com/newsroom/rss-feed.rss"],
    "https://www.eia.gov/rss/todayinenergy.xml":["https://www.eia.gov/rss/whatsnew.xml"]
}
def official_feed(url):
    from urllib.request import build_opener,HTTPRedirectHandler
    from urllib.parse import urljoin
    origin=urlsplit(url)
    class SafeRedirect(HTTPRedirectHandler):
        max_redirections=3
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            dest=urlsplit(urljoin(req.full_url,newurl))
            # Only the same publisher domain, HTTPS and standard port.
            a=(origin.hostname or "").removeprefix("www.")
            b=(dest.hostname or "").removeprefix("www.")
            if dest.scheme!="https" or a!=b or dest.username or dest.password or dest.port not in (None,443): return None
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    opener=build_opener(SafeRedirect())
    with opener.open(Request(url,headers={"User-Agent":"PrivateMarketRadar/1.0","Accept":"application/rss+xml,application/atom+xml,application/xml,text/xml"}),timeout=10) as response:
        body=response.read(2000001)
    if len(body)>2000000: raise ValueError("oversize")
    return parse_feed(body,{"id":"market_news","category":"finans"})

def direct_feeds():
    urls=("https://www.cnbc.com/id/100003114/device/rss/rss.html",
          "https://www.cnbc.com/id/10001147/device/rss/rss.html",
          "https://feeds.bloomberg.com/markets/news.rss",
          "https://www.ft.com/rss/home",
          "https://www.aa.com.tr/tr/rss/default?cat=ekonomi")
    rows=[];ok=0
    source={"id":"market_news","category":"finans"}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        def load(url):
            try: return parse_feed(read(url),source)
            except Exception: return None
        for got in pool.map(load,urls):
            if got is not None: ok+=1;rows.extend(x for x in got if trusted(x["url"]))
    return rows,ok


# Public issuer website fallback for incomplete EDGAR metadata, not a watchlist.
# The registry is consulted only when an issuer is in the private configuration.
PUBLIC_IR_SITES={"723125":"https://investors.micron.com/news/default.aspx"}
def issuer_events(entry,metadata):
    """Extract explicit future announcement dates from issuer-controlled news links."""
    from html.parser import HTMLParser
    from urllib.parse import urljoin,unquote
    from urllib.request import build_opener,HTTPRedirectHandler
    urls=[]
    configured=entry.get("investor_urls",[])
    for u in configured if isinstance(configured,list) else []:
        if not isinstance(u,str):continue
        p=urlsplit(u)
        if p.scheme=="https" and p.hostname and not p.username and not p.password and p.port in (None,443) and re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",p.hostname):
            urls.append(u)
    for key in ("investorWebsite","website"):
        u=metadata.get(key)
        if not isinstance(u,str) or not u.strip(): continue
        if "://" not in u: u="https://"+u
        p=urlsplit(u)
        if p.scheme!="https" or not p.hostname or p.username or p.password or p.port not in (None,443): continue
        if not re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",p.hostname): continue
        base=p.hostname.removeprefix("www.")
        if key=="investorWebsite":
            urls.extend([u, "https://"+p.hostname+"/news/default.aspx"])
        elif base.count(".")==1:
            urls.extend(["https://investors."+base+"/news/default.aspx","https://ir."+base+"/news/default.aspx"])
    fallback=PUBLIC_IR_SITES.get(str(metadata.get("cik","")).lstrip("0"))
    if fallback and not urls: urls[0:0]=[fallback,"https://"+urlsplit(fallback).hostname+"/overview/default.aspx"]
    class Links(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True);self.links=[];self.current=None
        def handle_starttag(self,tag,attrs):
            if tag=="a":
                self.current=[dict(attrs).get("href") or "",[]]
        def handle_data(self,data):
            if self.current is not None:self.current[1].append(data)
        def handle_endtag(self,tag):
            if tag=="a" and self.current is not None:
                self.links.append((self.current[0]," ".join(self.current[1])));self.current=None
    reached=False; events=[]
    for host in list(dict.fromkeys(urlsplit(u).hostname for u in urls))[:2]:
        try:
            feed=official_feed("https://"+host+"/rss/pressrelease.aspx")
            reached=True
            for row in feed:
                target=urlsplit(row["url"])
                if target.scheme=="https" and target.hostname==host and not target.username and not target.password:
                    events.extend(discover_events(entry,[row]))
            if events:break
        except Exception:continue
    for url in list(dict.fromkeys(urls))[:3] if not events else []:
        host=urlsplit(url).hostname
        class SameHost(HTTPRedirectHandler):
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                dest=urlsplit(urljoin(req.full_url,newurl))
                if dest.scheme!="https" or dest.hostname!=host or dest.username or dest.password or dest.port not in (None,443):return None
                return super().redirect_request(req,fp,code,msg,headers,newurl)
        try:
            with build_opener(SameHost()).open(Request(url,headers={"User-Agent":"PrivateMarketRadar/1.0","Accept":"text/html"}),timeout=7) as response:
                body=response.read(2000001)
            if len(body)>2000000:continue
            parser=Links();parser.feed(body.decode("utf-8","replace"));reached=True
            for href,label in parser.links:
                target=urlsplit(urljoin(url,href))
                if target.scheme!="https" or target.hostname!=host or target.username or target.password or target.port not in (None,443):continue
                if not re.search(r"/(?:news|newsroom|news-events|press-release|press-releases|news-releases|events|events-and-presentations|updates|investor)/",target.path,re.I):continue
                slug=unquote(target.path).rstrip("/").split("/")[-1]
                if slug.lower()=="default.aspx":slug=unquote(target.path).rstrip("/").split("/")[-2]
                slug=re.sub(r"[-_]+"," ",slug)
                label=" ".join(label.split())
                # Prefer the actual link text, otherwise the issuer's own dated announcement slug.
                for title in (label,slug):
                    if not title or not relevant(title,entry):continue
                    found=discover_events(entry,[{"title":title,"url":target._replace(query="",fragment="").geturl()}])
                    if found:events.extend(found);break
            if events:break
        except Exception:continue
    # Some issuer pages render their links with JavaScript. Search and sitemap
    # are discovery only; fetch the actual issuer announcement before accepting.
    if not events and urls:
        from defusedxml import ElementTree as ET
        from urllib.parse import parse_qs
        from radar import OPENER
        from html import unescape
        for host in list(dict.fromkeys(urlsplit(u).hostname for u in urls))[:2]:
            candidates=[]
            try:
                found=parse_feed(bing_feed('site:'+host+' "to report" results',"en-US"),{"id":"market_news","category":"finans"})
                for row in found:
                    u=row["url"]
                    p=urlsplit(u)
                    if p.hostname=="bing.com" or (p.hostname or "").endswith(".bing.com"):
                        u=parse_qs(p.query).get("url",[""])[0]
                    candidates.append(u)
            except Exception:pass
            try:
                sitemap="https://"+host+"/sitemap.xml"
                with OPENER.open(Request(sitemap,headers={"User-Agent":"PrivateMarketRadar/1.0"}),timeout=7) as response:
                    body=response.read(2000001)
                if len(body)<=2000000:
                    tree=ET.fromstring(body)
                    candidates.extend(x.text or "" for x in tree.iter() if x.tag.rsplit("}",1)[-1]=="loc")
            except Exception:pass
            checked=0
            for u in dict.fromkeys(candidates):
                p=urlsplit(u)
                if p.scheme!="https" or p.hostname!=host or p.username or p.password or p.port not in (None,443):continue
                slug=re.sub(r"[-_]+"," ",unquote(p.path))
                if not EVENT_HEADLINE.search(slug) or not EVENT_KIND.search(slug) or not EVENT_DATE.search(slug):continue
                if checked>=5:break
                checked+=1
                try:
                    with OPENER.open(Request(u,headers={"User-Agent":"PrivateMarketRadar/1.0","Accept":"text/html"}),timeout=7) as response:
                        body=response.read(2000001)
                    if len(body)>2000000:continue
                    html=body.decode("utf-8","replace")
                    titles=re.findall(r"<(?:title|h1)\b[^>]*>(.*?)</(?:title|h1)>",html,re.I|re.S)
                    for title in titles:
                        title=" ".join(unescape(re.sub(r"<[^>]+>"," ",title)).split())
                        result=discover_events(entry,[{"title":title,"url":p._replace(query="",fragment="").geturl()}])
                        if result:events.extend(result);break
                except Exception:continue
            if events:break
    unique={(e["symbol"],e["date"],e["title"].casefold()):e for e in events}
    return list(unique.values()),("matched" if unique else "empty" if reached else "unavailable" if urls else "not_configured")


def scan(entry,index=None,headers=None,shared_rows=()):
    symbol=entry["symbol"]
    rows=[]; status={}; events=[]
    source={"id":"market_news","category":"finans"}
    metadata={}
    if headers and index and entry.get("sec_symbol",ALIASES.get(symbol,symbol)).upper() in index:
        try:
            sec_items,metadata=sec_rows(dict(entry,sec_symbol=entry.get("sec_symbol",ALIASES.get(symbol,symbol))),index,headers)
            rows.extend(sec_items)
            status["sec"]="ok"
        except Exception: status["sec"]="error"
    if entry.get("investor_urls") or metadata:
        try:
            ir_events,ir_status=issuer_events(entry,metadata)
            events.extend(ir_events)
            status["issuer_calendar"]=ir_status
        except Exception:status["issuer_calendar"]="error"
    else:
        status["issuer_calendar"]="not_applicable" if symbol in {"BRENT","GOLD","XAUTRYG","KOSPI"} else "not_configured"
    for url in entry.get("official_feeds",[]):
        if urlsplit(url).scheme!="https": continue
        for candidate in [url]+FEED_REPLACEMENTS.get(url,[]):
            try:
                got=official_feed(candidate)
                official=[x for x in got if relevant(x["title"],entry)]
                rows.extend(official)
                events.extend(discover_events(entry,official))
                status["official"]="ok"
                break
            except Exception as exc:
                status["official"]="error"
    direct=[x for x in shared_rows if relevant(x["title"],entry)]
    rows.extend(direct)
    if direct: status["direct_publisher"]="matched"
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
    cutoff=dt.datetime.now(UTC)-dt.timedelta(hours=24)
    if not any(x["published_at"] and dt.datetime.fromisoformat(x["published_at"])>=cutoff for x in rows):
        try:
            fallback,bing_status=verified_bing(entry,source)
            rows.extend(fallback)
            status["bing_verified"]=bing_status
        except Exception: status["bing_verified"]="error"
    return symbol,rows,status,events

def calendar(events):
    """Authenticated Apps Script bridge; never log the URL, token or event payload."""
    endpoint=os.getenv("MARKET_CALENDAR_WEBAPP_URL","").strip()
    token=os.getenv("MARKET_CALENDAR_TOKEN","").strip()
    if not endpoint or not token:
        return {"status":"webapp_secrets_missing","verified_candidates":len(events),"created":0}
    if not re.fullmatch(r"https://script\.google\.com/macros/s/[A-Za-z0-9_-]+/exec",endpoint):
        raise RuntimeError("invalid calendar webapp URL")
    if not re.fullmatch(r"[a-fA-F0-9]{64}",token):
        raise RuntimeError("invalid calendar token format")
    from urllib.request import build_opener,HTTPRedirectHandler
    from urllib.parse import urljoin
    class ContentRedirect(HTTPRedirectHandler):
        max_redirections=2
        def redirect_request(self,req,fp,code,msg,headers,newurl):
            dest=urlsplit(urljoin(req.full_url,newurl))
            if code not in (302,303) or dest.scheme!="https" or dest.hostname!="script.googleusercontent.com" or dest.username or dest.password or dest.port not in (None,443):
                return None
            return Request(dest.geturl(),headers={"Accept":"application/json"},method="GET")
    opener=build_opener(ContentRedirect())
    def call(action,items=None):
        body={"token":token,"action":action}
        if items is not None: body["events"]=items
        try:
            request=Request(endpoint,data=json.dumps(body,ensure_ascii=True).encode(),headers={"Content-Type":"application/json","Accept":"application/json"},method="POST")
            with opener.open(request,timeout=25) as response:
                result=json.loads(response.read(65536))
            if not isinstance(result,dict):
                raise RuntimeError("calendar_invalid_response")
            if result.get("ok") is not True:
                error=result.get("error")
                allowed={"unauthorized","invalid_request","invalid_events","busy","processing_failed"}
                raise RuntimeError("calendar_"+error if isinstance(error,str) and error in allowed else "calendar_unacknowledged")
            return result
        except RuntimeError:
            raise
        except __import__("urllib.error",fromlist=["HTTPError"]).HTTPError as exc:
            raise RuntimeError("calendar_http_"+str(exc.code)) from None
        except (ValueError,UnicodeError):
            raise RuntimeError("calendar_non_json_response") from None
        except Exception:
            raise RuntimeError("calendar_webapp_network_error") from None
    def retry_call(action,items=None):
        import time
        for attempt in range(3):
            try:
                return call(action,items)
            except RuntimeError as exc:
                if attempt==2 or str(exc) not in {"calendar_webapp_network_error","calendar_busy","calendar_http_429","calendar_http_500","calendar_http_502","calendar_http_503","calendar_http_504"}:
                    raise
                time.sleep(2**attempt)
    health=retry_call("health")
    if health.get("status")!="ready": raise RuntimeError("calendar webapp not ready")
    unique={}
    for e in events:
        if e.get("verified") is not True: continue
        try:
            if dt.date.fromisoformat(e["date"])<dt.datetime.now(UTC).date(): continue
            url=canonical(e["url"])
            if not url or urlsplit(url).scheme!="https": continue
            if not re.fullmatch(r"[A-Za-z0-9.^=_-]{1,20}",e["symbol"]): continue
            if not isinstance(e["title"],str) or not 0<len(e["title"])<=250: continue
            unique[(e["symbol"],e["date"],e["title"])]=dict(symbol=e["symbol"],date=e["date"],title=e["title"],url=url,verified=True)
        except (ValueError,KeyError,TypeError): continue
    items=list(unique.values())
    totals={"status":"ready","verified_candidates":len(items),"created":0,"skipped":0,"rejected":0}
    for start in range(0,len(items),3):
        batch=items[start:start+3]
        reply=retry_call("events",batch)
        counts=[reply.get(k) for k in ("created","skipped","rejected")]
        if any(type(n) is not int or n<0 for n in counts) or sum(counts)!=len(batch):
            raise RuntimeError("calendar webapp response invalid")
        for k,n in zip(("created","skipped","rejected"),counts): totals[k]+=n
    if totals["rejected"]: totals["status"]="partial"
    return totals


def macro_events():
    """Read the official CPI release dates and FOMC meeting calendar; no estimates."""
    from html import unescape
    from zoneinfo import ZoneInfo
    bls="https://www.bls.gov/schedule/news_release/cpi.htm"
    fed="https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
    today=dt.datetime.now(ZoneInfo("America/New_York")).date()
    horizon=today+dt.timedelta(days=365)
    events=[]; status={}
    def plain(body):
        return " ".join(unescape(re.sub(r"<[^>]+>"," ",body.decode("utf-8","replace"))).split())
    def add(symbol,title,day,url):
        if today<=day<=horizon:
            events.append(dict(symbol=symbol,title=title,date=day.isoformat(),url=url,verified=True))
    try:
        body=plain(read(bls,{"User-Agent":"PrivateMarketRadar/1.0","Accept":"text/html"}))
        matches=re.findall(r"\b([A-Za-z]+)\s+(20\d{2})\s+([A-Za-z]+)\.?\s+(\d{1,2}),\s*(20\d{2})\s+0?8:30\s+AM\b",body)
        months={"jan":1,"feb":2,"mar":3,"apr":4,"may":5,"jun":6,"jul":7,"aug":8,"sep":9,"oct":10,"nov":11,"dec":12}
        if not matches: raise ValueError("no CPI schedule")
        n=0
        for ref,refyear,month,day,year in matches:
            if month[:3].lower() not in months or ref[:3].lower() not in months: continue
            d=dt.date(int(year),months[month[:3].lower()],int(day))
            add("CPI","ABD tüketici enflasyonu – "+ref+" "+refyear,d,bls);n+=1
        status["cpi"]="ok" if n else "empty"
    except Exception: status["cpi"]="error"
    try:
        body=plain(read(fed,{"User-Agent":"PrivateMarketRadar/1.0","Accept":"text/html"}))
        months={"January":1,"February":2,"March":3,"April":4,"May":5,"June":6,"July":7,"August":8,"September":9,"October":10,"November":11,"December":12}
        sections=list(re.finditer(r"\b(20\d{2}) FOMC Meetings\b",body))
        n=0
        for i,section in enumerate(sections):
            year=int(section.group(1))
            if year<today.year or year>horizon.year: continue
            end=sections[i+1].start() if i+1<len(sections) else len(body)
            text=body[section.end():end]
            text=re.split(r"Note:|Back to Top|Last Update:",text,maxsplit=1)[0]
            matches=list(re.finditer(r"\b("+"|".join(months)+r")\s+(\d{1,2})\s*[-–]\s*(\d{1,2})\b",text))
            for j,m in enumerate(matches):
                month,first,last=m.groups()
                if int(last)<int(first): continue
                day=dt.date(year,months[month],int(last))
                segment=text[m.end():matches[j+1].start() if j+1<len(matches) else len(text)]
                strategy=bool(re.search(r"Monetary Policy Strategy Meeting",segment,re.I))
                title="Para politikası strateji toplantısı (planlanan)" if strategy else "FOMC faiz kararı (planlanan)"
                add("FED",title,day,fed);n+=1
        status["fed"]="ok" if n else "empty"
    except Exception: status["fed"]="error"
    return events,status


def main():
    raw=os.getenv("MARKET_WATCHLIST_JSON")
    if not raw: raise RuntimeError("MARKET_WATCHLIST_JSON missing")
    if not os.getenv("DATABASE_URL"): raise RuntimeError("DATABASE_URL missing")
    config=json.loads(raw)
    entries=config["watchlist"]
    if not entries or len(entries)>500: raise ValueError("invalid watchlist")
    source_map=json.loads(os.getenv("MARKET_IR_SOURCES_JSON") or "{}")
    if not isinstance(source_map,dict):raise ValueError("invalid IR source map")
    entries=[dict(e,investor_urls=source_map.get(e["symbol"],e.get("investor_urls",[]))) for e in entries]
    company_entries=[e for e in entries if e["symbol"] not in {"BRENT","GOLD","XAUTRYG","KOSPI"}]
    print(json.dumps({"issuer_registry":{"companies":len(company_entries),"configured":sum(bool(e.get("investor_urls")) for e in company_entries)}}))
    db=Store(os.environ["DATABASE_URL"])
    try:
        if tuple(db.q("SELECT current_user,current_database()").fetchone())!=("radar_app","trend_radar"): raise RuntimeError("unexpected database identity")
        if db.q("SELECT pg_database_size(current_database())").fetchone()[0]>=700*1024*1024: raise RuntimeError("database budget limit")
        if db.q("SELECT COUNT(*) FROM radar_items").fetchone()[0]>=150000: raise RuntimeError("item budget limit")
        now=dt.datetime.now(UTC); cutoff=now-dt.timedelta(hours=24)
        added=failures=matched_symbols=0
        coverage={}
        discovered=0
        events=list(config.get("verified_events",[]))
        index,headers=sec_index()
        shared_rows,shared_feeds_ok=direct_feeds()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for symbol,rows,status,found_events in pool.map(lambda entry: scan(entry,index,headers,shared_rows),entries):
                events.extend(found_events)
                for provider,result in status.items():
                    key=provider+":"+result
                    coverage[key]=coverage.get(key,0)+1
                if not any(v in {"ok","matched","empty","empty_or_unrelated","verified","rss_ok_no_verified_article","rss_empty"} for v in status.values()): failures+=1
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
        print(json.dumps({"configured":len(entries),"all_sources_failed":failures,"publisher_or_official_rows":matched_symbols,"discovery_matched":discovered,"inserted":added,"coverage":coverage,"sec_enabled":bool(headers),"shared_publisher_feeds_ok":shared_feeds_ok}))
        print(json.dumps({"company_calendar_candidates":len(events)-len(config.get("verified_events",[]))}))
        macro,macro_status=macro_events()
        events.extend(macro)
        print(json.dumps({"macro_sources":macro_status,"macro_candidates":len(macro)}))
        print(json.dumps({"calendar":calendar(events)}))
        if failures: raise RuntimeError("one or more symbols have no reachable source")
    finally: db.close()

if __name__=="__main__":
    try: main()
    except Exception as exc:
        print("Market radar failed:",type(exc).__name__)
        if isinstance(exc,RuntimeError) and str(exc) in {"MARKET_WATCHLIST_JSON missing","DATABASE_URL missing","calendar credentials missing","one or more symbols have no reachable source","unexpected database identity"}: print(str(exc))
        if isinstance(exc,RuntimeError) and (re.fullmatch(r"calendar_(?:http_\d{3}|unauthorized|invalid_request|invalid_events|busy|processing_failed|unacknowledged|invalid_response|non_json_response|webapp_network_error)",str(exc)) or str(exc) in {"invalid calendar webapp URL","invalid calendar token format","calendar webapp not ready","calendar webapp response invalid"}): print(str(exc))
        raise SystemExit(1)
