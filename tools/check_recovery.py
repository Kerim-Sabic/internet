"""Supervise the packaged recorder, in a new profile with all NICs excluded.

This deliberately interrupts ONLY the process launched here, after verifying the
executable, immediate parent, exact data folder and command. No running instance
in the user's profile is touched.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import time
import uuid

import psutil
from app.runtime import locked
from app.storage import Database


def until(test, reason, timeout=25):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        value = test()
        if value:
            return value
        time.sleep(0.15)
    raise TimeoutError(reason)


def check(exe):
    exe = exe.resolve(strict=True)
    root = (Path("qa") / ("recovery-" + uuid.uuid4().hex)).resolve()
    root.mkdir(parents=True, exist_ok=False)
    db = Database(root/"vera.sqlite3").initialize()
    db.settings({"ethernet_guid":"unmatched-test-ethernet","wifi_guid":"unmatched-test-wireless",
                 "automatic_reports":False,"external":False,"remote_enabled":False})
    db.set("desired", True)
    db.set("jobs_ready", True)
    cmd = [str(exe),"--data-dir",str(root)]
    guard = subprocess.Popen([*cmd,"--guard"],cwd=root,creationflags=subprocess.CREATE_NO_WINDOW)
    result = {"profile":"ISOLATED NO-ADAPTER TEST"}
    try:
        def running(old=None):
            hb = db.get("heartbeat",{})
            return hb.get("pid") if hb.get("status")=="recording" and hb.get("pid")!=old else None
        pid = until(running, "no recording heartbeat")
        until(lambda:db.get("jobs",{}).get("checked_ms"), "job worker did not start")
        for flag in ("--guard", "--record"):
            sub = subprocess.run([*cmd,flag], timeout=10, cwd=root, check=True)
            assert sub.returncode == 0 and running() == pid
        result["duplicate_prevention"] = True
        victim = psutil.Process(pid)
        args = victim.cmdline()
        assert (victim.ppid()==guard.pid and Path(victim.exe()).samefile(exe)
                and args[1:] == cmd[1:] + ["--record"] and root.name.startswith("recovery-"))
        start = time.monotonic()
        victim.terminate()
        victim.wait(timeout=8)
        new = until(lambda:running(pid), "recorder did not restart")
        result["restart_seconds"] = round(time.monotonic()-start,3)
        result["restarts"] = db.get("restarts",0)
        result["new_process"] = new != pid
        until(lambda:any(e["data"].get("category")=="restart" for e in db.records("event")),
              "no restart evidence")
        db.set("desired",False)
        assert guard.wait(timeout=18)==0
        assert not locked(root/"guard.lock") and not locked(root/"recorder.lock")
        assert db.get("heartbeat")["status"]=="stopped"
        assert not db.samples(0,2**62,kind="gateway")
        assert not db.samples(0,2**62,kind="tcp")
        assert result["restarts"]==1
        assert db.check()=="ok"
        assert not any(e["data"].get("downtime") for e in db.records("incident"))
        result.update(integrity="ok", shutdown="clean", network_checks=0, restaurant_downtime=False)
        record = json.dumps(result,indent=2)
        (root/"outcome.json").write_text(record,encoding="utf-8")
        print(root,record)
    finally:
        db.set("desired",False)


if __name__=="__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("exe",type=Path)
    check(ap.parse_args().exe)
