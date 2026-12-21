import sqlite3
from pathlib import Path

import pytest

from app.model import Sample
from app.settings import validate, device
from app.storage import Database, summarize, unpack
from app.timeutil import MINUTE, DAY, utc_ms, midnight, local


def row(t, outcome="SUCCESS", interval=1000, **kw):
    data = Sample(t,t+2,t+14,12.0,2,"Ethernet","gateway","test",outcome,"PARTIALLY_VERIFIED",
                  1.5, {"value": "Ž"},interval,1,True).to_dict()
    return {**data, **kw}


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "recording.sqlite3").initialize()


def test_wal_batch_partial_query_and_reopen(db):
    with db.transaction() as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        db.write(c, [row(t) for t in range(0, 180000, 1000)])
    assert db.compact(120000) == 2
    assert db.bounds() == (0,179000)
    assert db.samples(55000,140000,limit=1) == [row(139000)]
    assert db.samples(59000,62000) == [row(59000),row(60000),row(61000)]
    assert [x["n"] for x in db.rollups(59000,121000)] == [1,60,1]
    assert db.samples(59000,62000,path="Wi-Fi") == []
    assert Database(db.path).initialize().check() == "ok"
    with db.transaction() as c:
        db.write(c, [row(59000,kind="link")])
    assert len(db.samples(59000,60000)) == 2
    db.compact(120000)
    assert len(list(db.iter_samples(0,180000))) == 181


def test_rollback_and_read_consistency(db):
    with pytest.raises(RuntimeError):
        with db.transaction() as c:
            db.write(c,[row(100)])
            raise RuntimeError("crash")
    assert db.bounds() == (None,None)
    with db.transaction() as c:
        db.write(c,[row(100)])
    with db.transaction(True) as reader:
        assert reader.execute("SELECT COUNT(*) FROM hot").fetchone()[0] == 1
        db.compact(MINUTE)
        assert reader.execute("SELECT COUNT(*) FROM hot").fetchone()[0] == 1
    assert list(db.iter_samples(0,200)) == [row(100)]


def test_missing_not_counted_and_overlap_clipped():
    values = [row(0,interval=2000),row(1000,"TIMEOUT"),row(2000,"MONITORING_GAP"),
              row(3000,"TIMEOUT",baseline=False), row(4900)]
    r = summarize(values,0,5000)[0]
    assert (r["observed_ms"], r["down_ms"], r["missing"]) == (2100,1000,2)
    assert r["loss_n"] == 3 and r["timeouts"] == 1
    assert summarize([row(500,kind="internet")],0,2000)[0]["observed_ms"] == 0


def test_retention_pins_and_daily(db):
    with db.transaction() as c:
        db.write(c,[row(DAY+i*MINUTE) for i in range(20)])
    db.compact(DAY*2,40)
    db.add_record("staff",DAY+10*MINUTE,{"type":"Order failed"})
    cfg = db.settings()
    db.maintain(40*DAY,cfg)
    assert len(db.samples(DAY,DAY*2)) == 11
    assert len(list(db.rollups(DAY,DAY*2))) == 20
    with db.transaction(True) as c:
        assert unpack(c.execute("SELECT stats FROM daily").fetchone()[0])[0]["n"] == 20


def test_incident_upsert_backup_restore(db,tmp_path):
    db.add_record("incident",500,{"end_ms":None},record_id="A")
    db.add_record("incident",500,{"end_ms":700},record_id="A")
    assert len(db.records("incident")) == 1
    with db.transaction(True) as c:
        assert c.execute("SELECT to_ms FROM pins").fetchone()[0] == 700+5*MINUTE
    path = db.backup(tmp_path/"backup.db")
    copy = db.restore(path,tmp_path/"restored.db")
    assert Database(copy).records("incident")[0]["data"]["end_ms"] == 700
    with pytest.raises(FileExistsError):
        db.backup(path)
    with pytest.raises(FileExistsError):
        db.restore(path, db.path)


def test_settings_are_atomic_and_fail_closed(db):
    assert not db.settings()["external"]
    with pytest.raises(ValueError):
        db.settings({"external": True,"cloud_url":"https://secret:test@example.org/"})
    assert not db.settings()["external"]
    assert device("Bar", "Printer", "USB", "10.1.1.1")["address"] == ""
    for address in ("0.0.0.0","8.8.8.8","127.0.0.1","999.1.2.3"):
        with pytest.raises(ValueError):
            device("POS", "POS","Ethernet",address)


def test_dst_local_midnights():
    import datetime as dt
    for date, hours in (("2026-03-29",23),("2026-10-25",25)):
        t = int(dt.datetime.fromisoformat(date+"T12:00+00:00").timestamp()*1000)
        assert midnight(t,1)-midnight(t)==hours*3600000
        assert local(midnight(t)).hour==0


def test_unrelated_or_newer_database_preserved(tmp_path):
    obj = Database(tmp_path/"existing.db")
    with obj.transaction() as c:
        c.execute("CREATE TABLE unrelated(n)")
    with pytest.raises(RuntimeError):
        obj.initialize()
    with obj.transaction() as c:
        c.execute("PRAGMA user_version=900")
    with pytest.raises(RuntimeError):
        obj.initialize()
