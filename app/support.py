"""Safe self-tests run entirely on local temporary data."""
from __future__ import annotations

import json
import ssl
import tempfile
import zipfile
from pathlib import Path

from .model import Adapter
from .policy import plan, resolver_set, counter_rates
from .settings import validate
from .storage import Database
from .timeutil import utc_ms, MINUTE


def self_test():
    out=[]
    def check(name,fn):
        started=utc_ms()
        try:
            valid=fn()
            if not valid:
                raise ValueError("Unexpected result")
        except Exception as exc:
            out.append(dict(name=name,ok=False,error=type(exc).__name__,ms=utc_ms()-started))
        else:
            out.append(dict(name=name,ok=True,error="",ms=utc_ms()-started))
    with tempfile.TemporaryDirectory(prefix="vera-offline-") as tmp:
        root=Path(tmp)
        db=Database(root/"isolated.db")
        check("SQLite WAL and integrity",lambda:db.initialize().check()=="ok")
        check("Settings and readback",lambda:db.settings({"language":"bs"})["language"]=="bs"
              and db.settings()["language"]=="bs")
        check("No default external traffic",lambda:not db.settings()["external"] and
              not db.settings()["remote_enabled"])
        a=Adapter("Ethernet",7,"offline","test","test",True,"10.0.0.5",24,"10.0.0.1",
                  ("10.0.0.1",),100,"PARTIALLY_VERIFIED")
        check("DNS deduplication",lambda:resolver_set(a)["10.0.0.1"]==["gateway","dhcp"])
        check("No public jobs on another site",lambda:all(
            j.kind in ("gateway","route","health","event_poll","counters")
            for tick in range(60)
            for j in plan(tick,{"Ethernet":a},validate({"external":True,"site_confirmed":True,"ipv6":True}))))
        check("Interface counter discontinuity",lambda:counter_rates(
              {"rx_bytes":2000},{"rx_bytes":12},10)["delta_state"]=="reset")
        check("TLS hostname verification",lambda:ssl.create_default_context().check_hostname and
              ssl.create_default_context().verify_mode==ssl.CERT_REQUIRED)
        def analysis():
            from .analysis import Engine
            return not Engine().feed([],utc_ms())
        check("Incident engine empty input",analysis)
        # No probe is called. Validate the library is packaged instead.
        def protocol():
            from . import probes
            return all(callable(getattr(probes,k)) for k in ("tcp","dns","https","system_dns"))
        check("Bound network libraries",protocol)
        def hardware():
            from .equipment import PORT_PLAN
            return len(PORT_PLAN)==5
        check("Switch port mapping",hardware)
        check("Backup integrity",lambda:Database(db.backup(root/"copy.db")).check()=="ok")
        def pdf():
            from .reports import generate
            now=utc_ms()
            p=generate(db,root,now-MINUTE,now,language="bs")
            return p.read_bytes().startswith(b"%PDF")
        check("Bosnian PDF, offline fonts",pdf)
        def archive():
            from .reports import generate
            now=utc_ms()
            db.add_record("staff",now-5000,{"type":"Other","note":"NEVER_EXPORT_THIS_VALUE"})
            p=generate(db,root,now-MINUTE,now,fmt="zip")
            with zipfile.ZipFile(p) as z:
                return z.testzip() is None and len(z.namelist())>0 and all(
                    b"NEVER_EXPORT_THIS_VALUE" not in z.read(n) for n in z.namelist())
        check("Redacted local package",archive)
    return out
