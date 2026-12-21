"""VERA Network Operations Center 1.0. Native dashboard and service entry point."""
from __future__ import annotations

import argparse
import multiprocessing
import os
from pathlib import Path
import sys

from app import runtime
from app.settings import home
from app.storage import Database
from app.timeutil import utc_ms


def main(argv=None):
    parser = argparse.ArgumentParser(prog="VeraNOC")
    parser.add_argument("--data-dir", type=Path, default=home(), help="Local recording folder")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--record", action="store_true", help="Run recorder in foreground")
    modes.add_argument("--guard", action="store_true", help="Monitor and restart the recorder")
    modes.add_argument("--jobs", action="store_true", help="Process scheduled local reports")
    modes.add_argument("--self-test", action="store_true", help="Run only offline checks")
    modes.add_argument("--tray", action="store_true", help="Start dashboard minimized")
    parser.add_argument("--seconds", type=int, help="Bounded recorder run")
    args = parser.parse_args(argv)
    root = args.data_dir.resolve()
    component = next((x for x in ("record","guard","jobs","self_test") if getattr(args,x)), "dashboard")
    try:
        if str(root).startswith(("\\\\","//")):
            raise ValueError("Choose a local storage folder.")
        if os.name=="nt":
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) == 4:
                raise ValueError("Network drives cannot be used for recordings.")
        runtime.start_logging(root, component)
        if args.self_test:
            from app.support import self_test
            from app.storage import encode
            report = self_test()
            (root/"self-test.json").write_text(encode(report), encoding="utf-8")
            if sys.stdout:
                print(encode(report))
            return int(not all(x["ok"] for x in report))
        db = Database(root/"vera.sqlite3")
        if not db.path.exists() or component == "dashboard":
            db.initialize()
        if args.guard:
            return runtime.supervise(db)
        if args.record:
            from app.monitor import record
            return record(db,args.seconds)
        if args.jobs:
            from app.jobs import process
            return process(db)
        with runtime.Lock(root/"dashboard.lock") as ours:
            if not ours:
                db.set("show",utc_ms())
                return 0
            from app.ui.dashboard import launch
            return launch(db, args.tray)
    except Exception as exc:
        runtime.LOG.exception("Application error in %s", component)
        if sys.stderr:
            print(str(exc),file=sys.stderr)
        if os.name=="nt" and component=="dashboard":
            import ctypes
            ctypes.windll.user32.MessageBoxW(None,
                f"VERA could not open. {exc}\nDetails are in {root}\\dashboard.log.",
                "VERA NOC", 0x10)
        return 1


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
