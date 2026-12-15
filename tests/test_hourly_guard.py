import sqlite3
import pytest
from hourly_guard import select_slot,claim,finish,market_slot

def test_delayed_primary_same_slot():
    assert select_slot("schedule","2026-12-14T12:45:00Z")==("2026-12-14T12:00:00Z","schedule")
    assert select_slot("schedule","2026-12-14T13:20:00Z")==("2026-12-14T12:00:00Z","schedule")

def test_neon_slot_and_manual_exclusion():
    assert select_slot("workflow_dispatch","2026-12-14T12:50:02Z","2026-12-14T12:00:00Z","inv-123")==("2026-12-14T12:00:00Z","neon_recovery")
    assert select_slot("workflow_dispatch","2026-12-14T12:50:02Z")== (None,"workflow_dispatch")
    assert select_slot("push","2026-12-14T12:50:02Z")== (None,"push")
    with pytest.raises(ValueError):
        select_slot("workflow_dispatch","2026-12-14T14:50:02Z","2026-12-14T12:00:00Z","inv-123")

class DB:
    def __init__(self):
        self.c=sqlite3.connect(":memory:")
        self.c.execute("CREATE TABLE radar_hourly_runs(slot TEXT PRIMARY KEY,run_id TEXT,trigger TEXT,status TEXT,started_at TEXT,finished_at TEXT,invocation_id TEXT)")
    def q(self,s,p=()):return self.c.execute(s,p)

def test_duplicate_guard_both_orders():
    for first,second in (("schedule","neon_recovery"),("neon_recovery","schedule")):
        db=DB()
        slot="2026-12-14T12:00:00Z"
        assert claim(db,slot,"1",first,"now")
        assert not claim(db,slot,"2",second,"now")
        finish(db,slot,"1","success","later")
        assert not claim(db,slot,"3",second,"later")
        assert db.q("SELECT run_id,status FROM radar_hourly_runs").fetchall()==[("1","success")]
        assert claim(db,"2026-12-14T13:00:00Z","4",second,"later")

def test_failed_primary_allows_one_recovery_retry():
    db=DB()
    slot="2026-12-14T12:00:00Z"
    assert claim(db,slot,"1","schedule","now")
    finish(db,slot,"1","failure","later")
    assert claim(db,slot,"2","neon_recovery","retry", "inv-123")
    finish(db,slot,"2","failure","retry-finished")
    assert not claim(db,slot,"3","neon_recovery","again", "inv-456")
    assert not claim(db,slot,"4","schedule","later")
    assert db.q("SELECT run_id,trigger,status,invocation_id FROM radar_hourly_runs").fetchall()==[
        ("2","neon_recovery","failure","inv-123")
    ]


def test_market_and_radar_claims_are_independent():
    for first_market in (True, False):
        db=DB()
        slot='2026-12-14T12:00:00Z'
        market=market_slot(slot)
        assert market_slot(None) is None
        assert market != slot
        first, second=(market,slot) if first_market else (slot,market)
        assert claim(db,first,'1','schedule','now')
        finish(db,first,'1','success','later')
        assert claim(db,second,'2','schedule','now')
        finish(db,second,'2','success','later')
        assert not claim(db,first,'3','neon_recovery','later')
        assert not claim(db,second,'4','schedule','later')
        assert db.q('SELECT COUNT(*) FROM radar_hourly_runs').fetchone()[0]==2

def test_stale_primary_reclaimed_but_not_active():
    db=DB(); slot='2026-12-14T12:00:00Z'
    assert claim(db,slot,'1','schedule','2026-12-14T12:37:00+00:00')
    assert not claim(db,slot,'2','neon_recovery','2026-12-14T12:43:00+00:00','inv-1')
    assert claim(db,slot,'3','neon_recovery','2026-12-14T12:52:00+00:00','inv-2')
    assert not claim(db,slot,'4','neon_recovery','2026-12-14T13:10:00+00:00','inv-3')
    finish(db,slot,'1','success','2026-12-14T13:11:00+00:00')
    assert db.q('SELECT run_id,status FROM radar_hourly_runs').fetchone()==('3','running')


def test_github_workflow_registers_only_primary_hourly_schedule():
    from pathlib import Path
    import re
    workflow = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "radar.yml"
    text = workflow.read_text(encoding="utf-8")
    block = text.split("  schedule:\n", 1)[1].split("  workflow_dispatch:", 1)[0]
    crons = re.findall(r"^\s*- cron: ['\"]([^'\"]+)['\"]", block, re.M)
    assert crons[0] == "37 * * * *"
    assert all(cron == "40 13 15 12 *" for cron in crons[1:])
