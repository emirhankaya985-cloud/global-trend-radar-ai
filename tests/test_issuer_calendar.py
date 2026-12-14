import datetime as dt
import sqlite3
from urllib.error import HTTPError
from issuer_calendar import parse_html, parse_ics, scan_issuer, AccessDenied, event_key, persist, pending_calendar, dedupe
TODAY=dt.date(2027,1,1)
ENTRY={"symbol":"EXAM","name":"Example Corp","investor_urls":["https://investor.example.com/events"]}
URL=ENTRY["investor_urls"][0]
def legacy(entry,rows): return []
def feed(*args): return []

def test_separate_date_and_title():
    body='<table><tr><td>January 8, 2027</td><td><a href="/events/123">Monthly Sales - December 2026</a></td></tr></table>'
    events,_,_=parse_html(body,URL,ENTRY,TODAY,legacy)
    assert len(events)==1 and events[0]["date"]=="2027-01-08" and events[0]["url"].endswith("/123")

def test_structured_event_and_foreign_url():
    body='<script type="application/ld+json">{"@type":"Event","name":"Q4 Earnings Call","startDate":"2027-01-20T10:00:00-05:00","url":"https://unknown.example.org/event"}</script>'
    events,_,_=parse_html(body,URL,ENTRY,TODAY,legacy)
    assert len(events)==1 and events[0]["url"]==URL

def test_past_ambiguous_and_cancelled():
    body='<table><tr><td>December 12, 2026</td><td>Earnings Call</td></tr><tr><td>Jan 8, 2027 and Jan 9, 2027</td><td>Investor Conference</td></tr><tr><td>Jan 8, 2027</td><td>Cancelled Earnings Call</td></tr></table>'
    assert parse_html(body,URL,ENTRY,TODAY,legacy)[0]==[]

def test_explicit_empty_is_not_javascript_placeholder():
    a=lambda _: b'<h2>Upcoming Events</h2><p>There are no upcoming events scheduled at this time.</p>'
    b=lambda _: b'<h2>Upcoming Events</h2><div id="events"></div>'
    assert scan_issuer(ENTRY,{},legacy,feed,TODAY,a)[1]=="empty_confirmed"
    assert scan_issuer(ENTRY,{},legacy,feed,TODAY,b)[1]=="empty_unverified"

def test_no_access_bypass():
    seen=[]
    def deny(url):
        seen.append(url)
        raise AccessDenied("http_403")
    entry=dict(ENTRY,investor_urls=[URL,"https://investor.example.com/other"])
    rows,status,details=scan_issuer(entry,{},legacy,feed,TODAY,deny)
    assert not rows and status=="blocked" and len(seen)==1 and details[0]["result"]=="http_403"

def test_explicit_404_reason():
    def missing(url): raise HTTPError(url,404,"not found",{},None)
    assert scan_issuer(ENTRY,{},legacy,feed,TODAY,missing)[2][0]["result"]=="http_404"

def test_ics_uses_start_not_publication():
    data="BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTAMP:20261201T000000Z\nDTSTART:20270108T130000Z\nSUMMARY:Monthly Sales - December 2026\nEND:VEVENT\nEND:VCALENDAR"
    assert parse_ics(data,URL,ENTRY,TODAY)[0]["date"]=="2027-01-08"

def test_neon_idempotency_contract():
    class DB:
        def __init__(self):
            self.c=sqlite3.connect(":memory:")
            self.c.execute("CREATE TABLE radar_calendar_events(event_key TEXT PRIMARY KEY,symbol TEXT,event_date TEXT,title TEXT,url TEXT,first_seen TEXT,last_seen TEXT,run_id TEXT,trigger TEXT,calendar_existing_id TEXT)")
        def q(self,sql,args=()): return self.c.execute(sql,args)
    db=DB()
    one=dict(symbol="EXAM",date="2027-01-08",title="Example Corp to Report Financial Results on January 8, 2027",url=URL,verified=True)
    two=dict(one,title="Q4 Earnings Call")
    assert event_key(one)==event_key(two)
    assert persist(db,[one],"1","schedule","2027-01-01T00:00:00Z")==[one]
    assert persist(db,[two],"2","schedule","2027-01-02T00:00:00Z")==[one]
    assert db.q("SELECT COUNT(*),MAX(run_id) FROM radar_calendar_events").fetchone()==(1,"2")

def test_existing_calendar_id_prevents_second_delivery():
    class DB:
        def __init__(self):
            self.c=sqlite3.connect(":memory:")
            self.c.execute("CREATE TABLE radar_calendar_events(event_key TEXT PRIMARY KEY,symbol TEXT,event_date TEXT,title TEXT,url TEXT,first_seen TEXT,last_seen TEXT,run_id TEXT,trigger TEXT,calendar_existing_id TEXT)")
        def q(self,sql,args=()): return self.c.execute(sql,args)
    db=DB()
    e=dict(symbol="EXAM",date="2027-01-08",title="Q4 Earnings Call",url=URL,verified=True)
    events=persist(db,[e],"1","schedule","2027-01-01T00:00:00Z")
    assert pending_calendar(db,events)==[e]
    db.q("UPDATE radar_calendar_events SET calendar_existing_id=? WHERE event_key=?",("verified-calendar-id",event_key(e)))
    events=persist(db,[e],"2","schedule","2027-01-02T00:00:00Z")
    assert pending_calendar(db,events)==[]

def test_webcast_action_not_event_title():
    body='<table><tr><td>January 8, 2027</td><td><h3>Security Deep Dive Webcast</h3><a href="/events/webcast">Listen to webcast</a></td></tr></table>'
    events,_,_=parse_html(body,URL,ENTRY,TODAY,legacy)
    assert events[0]["title"]=="Security Deep Dive Webcast"

def test_duplicate_table_and_detail_titles_are_one_event():
    e=dict(symbol="EXAM",date="2027-01-08",title="OT Security Deep Dive Webcast",url=URL,verified=True)
    other=dict(e,title="OT Security Deep Dive Webcast Add to Outlook Add to Google Calendar Listen to webcast")
    assert event_key(e)==event_key(other)
    assert dedupe([other,e])==[e]

def test_provisional_event_is_not_published():
    html='<h2>Upcoming Events</h2><table><tr><td>February 24, 2027</td><td>Q4 Earnings Results</td><td>Provisional date</td></tr></table>'
    got,_,state=parse_html(html,URL,ENTRY,TODAY,legacy)
    assert got==[] and state=="tentative_only"

def test_past_only_page_and_coming_soon_are_distinguished():
    html='<h2>Past Events</h2><article><h3>Investor Conference</h3><time>December 9, 2026</time></article>'
    assert scan_issuer(ENTRY,{},legacy,feed,TODAY,lambda _:html.encode())[1]=="past_only"
    html='<h2>Upcoming Events</h2><p>More events are coming soon.</p>'
    assert scan_issuer(ENTRY,{},legacy,feed,TODAY,lambda _:html.encode())[1]=="empty_confirmed"
