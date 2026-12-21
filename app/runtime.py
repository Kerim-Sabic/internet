"""Process lifetime, crash detection and local single-instance controls."""
from __future__ import annotations

import contextlib
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import subprocess
import sys
import time

from .storage import Database
from .timeutil import utc_ms

LOG = logging.getLogger("vera")
APP_ID = "Vera.NOC.Desktop.1"


def start_logging(root: Path, name: str):
    root.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(root / (name + ".log"), maxBytes=512_000,
                                  backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOG.setLevel(logging.INFO)
    LOG.addHandler(handler)


class Lock:
    """Exclusive byte-range lock released automatically when a process dies."""
    def __init__(self, path):
        self.path = Path(path)
        self.f = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = self.path.open("a+b")
        if f.tell() == 0:
            f.write(b"0")
            f.flush()
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self.f = f
        return True

    def release(self):
        if self.f is not None:
            self.f.close()
            self.f = None

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()


def locked(path):
    with Lock(path) as ours:
        return not ours


def command():
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).resolve().parent.parent / "vera.py")]


def child(root, *args):
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    return subprocess.Popen([*command(), "--data-dir", str(root), *args],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True,
                            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}, **options)


def recording(db):
    hb = db.get("heartbeat", {})
    return hb.get("status") == "recording" and -1000 <= utc_ms()-hb.get("time_ms",0) <= 6000


def start(db):
    db.set("desired", True)
    if not locked(db.path.parent / "guard.lock"):
        return child(db.path.parent, "--guard")
    return None


def stop(db):
    db.set("desired", False)


def awake(enabled):
    if os.name == "nt":
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED. Never request ES_DISPLAY_REQUIRED.
        return bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | int(enabled)))
    return False


def startup(enabled: bool):
    """An explicit opt-in only. User scope. No Windows service or elevation."""
    if os.name != "nt":
        raise OSError("Startup is available on Windows.")
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                        winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, "VeraNOC", 0, winreg.REG_SZ,
                              subprocess.list2cmdline([*command(), "--tray"]))
        else:
            with contextlib.suppress(FileNotFoundError):
                winreg.DeleteValue(key, "VeraNOC")


def supervise(db: Database):
    """Only the owner of a child may restart it. A PID from disk is never killed."""
    root = db.path.parent
    with Lock(root/"guard.lock") as ours:
        if not ours:
            return 0
        proc = None
        restarts = 0
        next_retry = next_jobs = 0.0
        jobs = None
        created = stale_since = None
        while True:
            try:
                should_run = db.get("desired", True)
                now = time.monotonic()
                if not should_run:
                    if proc is None or proc.poll() is not None:
                        break
                    try:
                        proc.wait(timeout=12)
                    except subprocess.TimeoutExpired:
                        if db.get("desired", False):
                            continue
                        proc.terminate()
                        proc.wait(timeout=5)
                    if not db.get("desired", False):
                        break
                if proc is not None and proc.poll() is not None:
                    if proc.returncode != 0:
                        restarts += 1
                        next_retry = now + min(60, 2 ** min(6, restarts-1))
                        db.add_record("event", utc_ms(), {"category":"recorder_exit",
                                      "exit_code":proc.returncode, "restart":restarts})
                    proc = None
                if proc is None and now >= next_retry and not locked(root/"recorder.lock"):
                    proc = child(root, "--record")
                    created, stale_since = now, None
                    db.set("restarts", restarts)
                if proc and now - created > 20:
                    hb = db.get("heartbeat", {})
                    # Wait through sleep/resume, low disk or transient storage stalls.
                    fresh = (hb.get("pid") == proc.pid and
                             abs(utc_ms()-hb.get("time_ms",0)) <= 12_000)
                    stale_since = None if fresh else (stale_since or now)
                    if stale_since and now - stale_since > 45:
                        if hb.get("status") != "low_storage":
                            db.add_record("event", utc_ms(), {"category":"stalled_recorder"})
                            proc.terminate()
                            proc.wait(timeout=5)
                        stale_since = None
                if now >= next_jobs and (jobs is None or jobs.poll() is not None):
                    next_jobs = now + 60
                    if db.get("jobs_ready", False):
                        jobs = child(root, "--jobs")
                time.sleep(1)
            except Exception:
                LOG.exception("Recorder supervisor will retry")
                time.sleep(3)
        return 0
