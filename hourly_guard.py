"""One durable production claim per scheduled UTC hour."""
import datetime as dt
import json
import os
import re
from urllib.request import Request,urlopen

UTC=dt.timezone.utc
SLOT_FORMAT="%Y-%m-%dT%H:00:00Z"

def latest_slot(when):
    return (when.astimezone(UTC)-dt.timedelta(minutes=37)).replace(minute=0,second=0,microsecond=0).strftime(SLOT_FORMAT)

def select_slot(event,created_at,recovery_slot="",invocation=""):
    created=dt.datetime.fromisoformat(created_at.replace("Z","+00:00"))
    if event=="schedule":
        return latest_slot(created),"schedule"
    if event=="workflow_dispatch" and (recovery_slot or invocation):
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,160}",invocation): raise ValueError("invalid recovery invocation")
        slot=dt.datetime.strptime(recovery_slot,SLOT_FORMAT).replace(tzinfo=UTC)
        if slot.strftime(SLOT_FORMAT)!=recovery_slot: raise ValueError("invalid recovery slot")
        due=slot+dt.timedelta(minutes=50)
        if not due-dt.timedelta(minutes=1)<=created<=due+dt.timedelta(minutes=15): raise ValueError("stale recovery dispatch")
        return recovery_slot,"neon_recovery"
    return None,event

def current_slot(event):
    recovery=os.getenv("RADAR_RECOVERY_SLOT","")
    invocation=os.getenv("RADAR_RECOVERY_INVOCATION","")
    if event!="schedule" and not (event=="workflow_dispatch" and (recovery or invocation)):
        return None,event
    run=os.environ["GITHUB_RUN_ID"]
    token=os.environ["RADAR_ACTIONS_READ_TOKEN"]
    if not re.fullmatch(r"\d+",run): raise ValueError("invalid run id")
    url="https://api.github.com/repos/emirhankaya985-cloud/global-trend-radar-ai/actions/runs/"+run
    req=Request(url,headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json","User-Agent":"GlobalTrendRadarSlot","X-GitHub-Api-Version":"2022-11-28"})
    with urlopen(req,timeout=10) as response:
        info=json.load(response)
    if str(info.get("id"))!=run or info.get("event")!=event or info.get("head_branch")!="main": raise ValueError("unexpected run metadata")
    return select_slot(event,info["created_at"],recovery,invocation)

def market_slot(slot):
    """Keep market collection claims separate from Global Trend Radar claims."""
    return f"market:{slot}" if slot is not None else None

def claim(db,slot,run_id,trigger,stamp,invocation=""):
    # Recovery may reclaim a stale primary after the serialized workflow timed out.
    try:
        stale=(dt.datetime.fromisoformat(stamp)-dt.timedelta(minutes=10)).isoformat(timespec='seconds')
    except ValueError:
        stale=None
    changed=db.q("""
        INSERT INTO radar_hourly_runs(slot,run_id,trigger,status,started_at,invocation_id)
        VALUES (?,?,?,'running',?,?)
        ON CONFLICT(slot) DO UPDATE SET
            run_id=excluded.run_id, trigger=excluded.trigger, status='running',
            started_at=excluded.started_at, finished_at=NULL, invocation_id=excluded.invocation_id
        WHERE excluded.trigger='neon_recovery'
          AND radar_hourly_runs.trigger<>'neon_recovery'
          AND (radar_hourly_runs.status IN ('failure','cancelled')
               OR (radar_hourly_runs.status='running' AND radar_hourly_runs.started_at<=?))
    """,(slot,run_id,trigger,stamp,invocation,stale)).rowcount
    db.c.commit()
    return changed==1

def finish(db,slot,run_id,status,stamp):
    db.c.rollback()
    db.q("UPDATE radar_hourly_runs SET status=?,finished_at=? WHERE slot=? AND run_id=?",(status,stamp,slot,run_id))
    db.c.commit()
