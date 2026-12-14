"""Conservative issuer calendar parsing; no guessed dates or access workarounds."""
import datetime as dt
import json
import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from urllib.robotparser import RobotFileParser

AGENT = "PrivateMarketRadar/1.0"
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
KIND = re.compile(r"\b(earnings|financial (?:results|call)|quarter(?:ly)? results|annual (?:meeting|general meeting)|(?:shareholders?|stockholders?) meeting|meeting of (?:shareholders|stockholders)|investor (?:day|meeting|event|conference|briefing)|capital markets day|monthly (?:sales|revenue)|conference|fireside chat|innovation day|webcast)\b", re.I)
CALENDAR = re.compile(r"(?:events?|calendar|webcasts?|presentations)", re.I)
EMPTY = re.compile(r"\b(?:no upcoming (?:investor )?events|there are no upcoming events|investor events are coming soon|more events are coming soon|no upcoming events (?:are )?(?:currently )?scheduled)\b", re.I)
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)"
DATE = re.compile(r"\b(?:20\d{2}-\d{2}-\d{2}|" + MONTH + r"\.?\s+\d{1,2},?\s+20\d{2}|\d{1,2}\s+" + MONTH + r"\.?\s+20\d{2})\b", re.I)
DENIED = {401, 403, 429, 451}

def clean(value):
    return " ".join(str(value or "").split())

def valid(url):
    try:
        p = urlsplit(url)
        return bool(p.scheme == "https" and p.hostname and not p.username and not p.password
                    and p.port in (None,443) and re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",p.hostname))
    except (ValueError, TypeError):
        return False

def same_host(a,b):
    return valid(a) and valid(b) and urlsplit(a).hostname.removeprefix("www.") == urlsplit(b).hostname.removeprefix("www.")

def official_url(base, value):
    if not isinstance(value,str): return base
    candidate = urljoin(base,value)
    return urlsplit(candidate)._replace(fragment="").geturl() if same_host(base,candidate) else base

def dates(text):
    out=set()
    for match in DATE.finditer(clean(text)):
        value=match.group().replace(".","").replace(",","")
        value=re.sub(r"\bSept\b","Sep",value,flags=re.I)
        try:
            out.add(dt.date.fromisoformat(value))
            continue
        except ValueError:
            pass
        for fmt in ("%B %d %Y","%b %d %Y","%d %B %Y","%d %b %Y"):
            try:
                out.add(dt.datetime.strptime(value,fmt).date())
                break
            except ValueError:
                continue
    return out

def strip_controls(title):
    return re.split(r"\s+(?:add to (?:outlook|google calendar|calendar)|listen to (?:the )?webcast|watch (?:the )?webcast|register for (?:the )?webcast|click here to (?:listen|watch)|download (?:the )?(?:presentation|transcript))\b",clean(title),maxsplit=1,flags=re.I)[0].strip()

def event(symbol,title,day,url,today):
    title=strip_controls(title)
    if not isinstance(day,dt.date) or not today <= day <= today+dt.timedelta(days=365): return None
    if not KIND.search(title) or len(title)>250 or not valid(url): return None
    if re.search(r"\b(cancelled|canceled|postponed|tentative|provisional|estimated|unconfirmed)\b",title,re.I): return None
    return dict(symbol=symbol,title=title,date=day.isoformat(),url=url,verified=True)

def event_key(e):
    # Earnings release and call are one calendar event on a given issuer/date.
    title=strip_controls(e["title"]).casefold()
    if re.search(r"\b(earnings|financial (?:results|call)|quarter(?:ly)? results)\b",title):
        kind="earnings"
    elif re.search(r"\bmonthly (?:sales|revenue)\b",title):
        kind="monthly-sales"
    elif re.search(r"\b(?:annual (?:general )?meeting|meeting of (?:shareholders|stockholders)|(?:shareholders?|stockholders?) meeting)\b",title):
        kind="annual-meeting"
    else:
        kind=re.sub(r"[^a-z0-9]+"," ",DATE.sub("",title)).strip()
    return "|".join((e["symbol"].upper(),e["date"],kind))

def dedupe(events):
    out={}
    for e in events:
        out.setdefault(event_key(e),dict(e,title=strip_controls(e["title"])))
    return list(out.values())

class Node:
    def __init__(self,tag="",attrs=()):
        self.tag=tag
        self.attrs=dict(attrs)
        self.children=[]
    def nodes(self):
        queue=[self]
        while queue:
            n=queue.pop()
            yield n
            queue.extend(x for x in reversed(n.children) if isinstance(x,Node))
    def text(self):
        out=[]
        queue=[self]
        while queue:
            n=queue.pop()
            if isinstance(n,str): out.append(n)
            elif n.tag not in ("script","style","noscript"): queue.extend(reversed(n.children))
        return clean(" ".join(out))

class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root=Node()
        self.stack=[self.root]
    def handle_starttag(self,tag,attrs):
        n=Node(tag,attrs)
        self.stack[-1].children.append(n)
        if tag not in VOID: self.stack.append(n)
    def handle_startendtag(self,tag,attrs):
        self.stack[-1].children.append(Node(tag,attrs))
    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,0,-1):
            if self.stack[i].tag==tag:
                del self.stack[i:]
                break
    def handle_data(self,data):
        self.stack[-1].children.append(data)

def objects(value):
    pending=[value]
    while pending:
        x=pending.pop()
        if isinstance(x,dict):
            yield x
            pending.extend(x.values())
        elif isinstance(x,list):
            pending.extend(x)

def parse_html(body,url,entry,today,legacy):
    tree=Tree()
    tree.feed(body)
    nodes=list(tree.root.nodes())
    text=tree.root.text()
    path=urlsplit(url).path
    calendar_page=bool(CALENDAR.search(path)) and not re.search(r"(?:press.release|news.release|newsroom|financial.release|release.detail)",path,re.I)
    result=[]
    links=[]
    for n in nodes:
        if n.tag=="script" and (n.attrs.get("type") or "").lower()=="application/ld+json":
            try:
                data=json.loads("".join(x for x in n.children if isinstance(x,str)))
                for item in objects(data):
                    types=item.get("@type",[])
                    if isinstance(types,str): types=[types]
                    if not any(str(t).rsplit("/",1)[-1] in ("Event","BusinessEvent") for t in types): continue
                    if re.search(r"cancel|postpon|reschedul",str(item.get("eventStatus","")),re.I): continue
                    ds=dates(str(item.get("startDate",""))[:10])
                    if len(ds)!=1: continue
                    got=event(entry["symbol"],item.get("name"),next(iter(ds)),official_url(url,item.get("url")),today)
                    if got: result.append(got)
            except (ValueError,TypeError,RecursionError):
                pass
        if n.tag in ("a","link"):
            href=n.attrs.get("href")
            if not href: continue
            target=official_url(url,href)
            if target==url or not same_host(url,target): continue
            p=urlsplit(target)
            if p.path.lower().endswith((".pdf",".zip",".jpg",".png")): continue
            title=n.text()
            if n.tag=="a":
                result.extend(legacy(entry,[{"title":title,"url":target}]))
            label=title+" "+p.path+" "+str(n.attrs.get("type",""))
            if re.search(r"\b(?:past|archive[d]?|historical)\b",label,re.I): continue
            if CALENDAR.search(label) or re.search(r"(?:rss|\.ics\b|press.releases|news.releases)",label,re.I):
                # Prefer calendar navigation and advertised feeds, never external links.
                rank=0 if CALENDAR.search(title) and len(title)<65 else 1 if re.search(r"rss|\.ics\b",label,re.I) else 2
                links.append((rank,target))
        if n.tag in ("h1","h2"):
            result.extend(legacy(entry,[{"title":n.text(),"url":url}]))
    if calendar_page:
        for n in nodes:
            cls=str(n.attrs.get("class",""))
            is_block=n.tag in ("tr","article","li") or bool(re.search(r"\b(?:event|calendar)[-_](?:item|row|card|detail|entry|container|list-item)\b",cls,re.I))
            if not is_block: continue
            value=n.text()
            if not value or len(value)>700: continue
            if re.search(r"\b(?:cancelled|canceled|postponed|provisional|tentative|estimated|unconfirmed)\b",value,re.I): continue
            ds=dates(value)
            # Machine-readable event dates are useful even when date is outside title.
            for child in n.nodes():
                if child.tag=="time": ds.update(dates(str(child.attrs.get("datetime",""))[:10]))
            if len(ds)!=1: continue
            titles=[]
            for child in n.nodes():
                if child.tag in ("h2","h3","h4","h5","a","td") and KIND.search(child.text()):
                    title=strip_controls(child.text())
                    if child.tag=="td":
                        title=strip_controls(" ".join(x if isinstance(x,str) else x.text() for x in child.children if isinstance(x,str) or x.tag not in ("a","button")))
                    if not KIND.search(title): continue
                    if re.match(r"^(?:listen|watch|view|download|click|register|add to|replay|event details)\b",title,re.I): continue
                    if len(title)<=250: titles.append((title,official_url(url,child.attrs.get("href"))))
            # Do not synthesize an event title from unrelated surrounding text.
            if not titles: continue
            title,target=next(((t,u) for t,u in titles if u!=url),titles[0])
            got=event(entry["symbol"],title,next(iter(ds)),target,today)
            if got: result.append(got)
    state="unverified"
    if calendar_page:
        headings=[n.text().casefold() for n in nodes if n.tag in ("h1","h2","h3","h4")]
        if EMPTY.search(text): state="empty_confirmed"
        elif re.search(r"\bprovisional date\b",text,re.I): state="tentative_only"
        elif any(x=="past events" for x in headings) and not any("upcoming events" in x for x in headings):
            ds=dates(text)
            if ds and max(ds)<today: state="past_only"
    return dedupe(result),[u for _,u in sorted(set(links))],state

def parse_ics(body,url,entry,today):
    body=re.sub(r"\r?\n[ \t]","",body)
    out=[]
    for part in re.findall(r"BEGIN:VEVENT\r?\n(.*?)\r?\nEND:VEVENT",body,re.S):
        fields={}
        for line in part.splitlines():
            key,sep,value=line.partition(":")
            if sep: fields[key.split(";",1)[0].upper()]=value
        if fields.get("STATUS","").upper() in ("CANCELLED","TENTATIVE"): continue
        raw=fields.get("DTSTART","")
        if not re.fullmatch(r"\d{8}(?:T\d{6}Z?)?",raw): continue
        try: day=dt.datetime.strptime(raw[:8],"%Y%m%d").date()
        except ValueError: continue
        got=event(entry["symbol"],fields.get("SUMMARY","").replace(r"\,",",").replace(r"\;",";"),day,official_url(url,fields.get("URL")),today)
        if got: out.append(got)
    return dedupe(out)

class AccessDenied(Exception):
    pass

class OfficialReader:
    def __init__(self):
        self.robots={}
    def raw(self,url):
        class Redirect(HTTPRedirectHandler):
            max_redirections=3
            def redirect_request(self,req,fp,code,msg,headers,newurl):
                target=urljoin(req.full_url,newurl)
                if not same_host(url,target): return None
                return super().redirect_request(req,fp,code,msg,headers,target)
        with build_opener(Redirect()).open(Request(url,headers={"User-Agent":AGENT,"Accept":"text/html, application/rss+xml, application/atom+xml, text/calendar, application/xml, text/plain"}),timeout=7) as response:
            body=response.read(2000001)
            if len(body)>2000000: raise ValueError("response_limit")
            return body
    def __call__(self,url):
        host=urlsplit(url).hostname
        if host not in self.robots:
            rp=RobotFileParser()
            try:
                rp.parse(self.raw("https://"+host+"/robots.txt").decode("utf-8","replace").splitlines())
            except HTTPError as exc:
                if exc.code in DENIED: raise AccessDenied("robots_http_"+str(exc.code)) from None
                if exc.code not in (404,410): raise
                rp.parse([])
            self.robots[host]=rp
        if not self.robots[host].can_fetch(AGENT,url): raise AccessDenied("robots_disallow")
        try: body=self.raw(url)
        except HTTPError as exc:
            if exc.code in DENIED: raise AccessDenied("http_"+str(exc.code)) from None
            raise
        if re.search(rb"<title[^>]*>\s*(?:access denied|just a moment|attention required|request blocked|forbidden|captcha)",body[:8192],re.I):
            raise AccessDenied("access_challenge")
        return body

def scan_issuer(entry,metadata,legacy,parse_feed,today=None,reader=None):
    today=today or dt.datetime.now(dt.timezone.utc).date()
    reader=reader or OfficialReader()
    configured=entry.get("investor_urls",[])
    urls=[u for u in configured if valid(u)] if isinstance(configured,list) else []
    ir=metadata.get("investorWebsite")
    if isinstance(ir,str) and "://" not in ir: ir="https://"+ir
    if valid(ir): urls.append(ir)
    queue=list(dict.fromkeys(urls))
    visited=set()
    attempts=[]
    events=[]
    states=set()
    reached=False
    blocked=False
    while queue and len(visited)<5:
        url=queue.pop(0)
        if url in visited: continue
        visited.add(url)
        try:
            raw=reader(url)
            body=raw.decode("utf-8","replace")
            if "BEGIN:VCALENDAR" in body[:200]:
                got=parse_ics(body,url,entry,today)
                links=[]; state="unverified"
            elif re.search(r"<(?:rss|feed)\b",body[:1000],re.I):
                rows=parse_feed(raw,{"id":"market_news","category":"finans"})
                got=[]
                for row in rows:
                    if same_host(url,row["url"]): got.extend(legacy(entry,[row]))
                links=[]; empty=False
            else:
                got,links,state=parse_html(body,url,entry,today,legacy)
            reached=True
            events.extend(got)
            states.add(state)
            attempts.append(dict(url=url,result="ok",events=len(got),page_state=state))
            queue.extend(x for x in links if x not in visited and x not in queue)
        except AccessDenied as exc:
            attempts.append(dict(url=url,result=str(exc)))
            blocked=True
            # Never try mirrors, alternate protocols or other routes after explicit denial.
            break
        except HTTPError as exc:
            attempts.append(dict(url=url,result="http_"+str(exc.code)))
            if exc.code in DENIED:
                blocked=True
                break
        except Exception as exc:
            attempts.append(dict(url=url,result=type(exc).__name__))
    result=dedupe(events)
    status=("matched" if result else "blocked" if blocked else "tentative_only" if "tentative_only" in states else "empty_confirmed" if "empty_confirmed" in states else "past_only" if "past_only" in states else "empty_unverified" if reached else "unavailable" if urls else "not_configured")
    return result,status,attempts

def persist(db,events,run_id,trigger,now):
    """Store verified company events; preserve initial title/URL for bridge idempotency."""
    out=[]
    for e in dedupe([x for x in events if isinstance(x,dict) and x.get("verified") is True and valid(x.get("url")) and all(isinstance(x.get(k),str) and x[k] for k in ("symbol","date","title"))]):
        try: day=dt.date.fromisoformat(e["date"])
        except (TypeError,ValueError,KeyError): continue
        if day<dt.date.fromisoformat(now[:10]): continue
        key=event_key(e)
        db.q("""INSERT INTO radar_calendar_events(event_key,symbol,event_date,title,url,first_seen,last_seen,run_id,trigger)
                VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(event_key) DO UPDATE SET last_seen=excluded.last_seen,run_id=excluded.run_id,trigger=excluded.trigger""",
             (key,e["symbol"],e["date"],e["title"],e["url"],now,now,run_id,trigger))
        row=db.q("SELECT symbol,event_date,title,url FROM radar_calendar_events WHERE event_key=?",(key,)).fetchone()
        out.append(dict(zip(("symbol","date","title","url"),row),verified=True))
    db.c.commit()
    return out

def pending_calendar(db,events):
    """Do not recreate events independently verified in the user calendar."""
    return [e for e in events if not db.q("SELECT calendar_existing_id FROM radar_calendar_events WHERE event_key=?",(event_key(e),)).fetchone()[0]]
