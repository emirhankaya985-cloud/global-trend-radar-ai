import datetime as dt
import send_digest

class DB:
    def __init__(self,row,days=1): self.row=row; self.days=days
    def q(self,sql,args):
        assert "FROM radar_public_digests" in sql
        assert "radar_turkish_digests" not in sql
        assert args==(self.days,dt.date(2026,11,26))
        return self
    def fetchone(self): return self.row

def test_public_digest():
    assert send_digest.message_for(DB(("Türkçe özet",)),dt.date(2026,11,26))=="Türkçe özet"

def test_missing_digest():
    assert send_digest.message_for(DB(None),dt.date(2026,11,26)) is None

def test_weekly_digest():
    assert send_digest.message_for(DB(("Haftalık",),7),dt.date(2026,11,26),7)=="Haftalık"

def test_periods():
    assert send_digest.due_periods(dt.date(2026,11,26))==[1]
    assert send_digest.due_periods(dt.date(2026,11,30))==[1,7]
    assert send_digest.due_periods(dt.date(2026,12,1))==[1,30]
    assert send_digest.due_periods(dt.date(2027,2,1))==[1,7,30]

def test_missing_public_digest_generated_once(tmp_path,monkeypatch):
    import radar
    monkeypatch.setenv('RADAR_SQLITE',str(tmp_path/'digest.sqlite3'))
    db=radar.Store()
    try:
        now=dt.datetime.now(dt.timezone.utc)
        today=now.date()
        source={'id':'public','enabled':True,'category':'teknoloji'}
        row={'id':'public-id','source':'public','category':'teknoloji','title':'Public trend','url':'https://example.org/public','published_at':None,'first_seen':now.isoformat(),'topic':'public trend','signal':None}
        db.add(row)
        db.add(dict(row,id='private-id',source='private',title='Private market',url='https://example.org/private'))
        db.c.commit()
        msg=send_digest.ensure_public_digest(db,today,1,now,[source])
        assert 'Public trend' in msg and 'Private market' not in msg
        assert send_digest.ensure_public_digest(db,today,1,now,[source])==msg
        assert db.q('SELECT COUNT(*),MAX(public_count) FROM radar_public_digests').fetchone()==(1,1)
    finally: db.close()
