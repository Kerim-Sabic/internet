"""All deliveries are captured by test doubles. Never contact a provider."""
from __future__ import annotations

from datetime import datetime
import os
from unittest.mock import MagicMock

import pytest

from app import alerts
from app.timeutil import ZONE, DAY, MINUTE
from tests.test_integration import T, LAN, WLAN, database, sample


def consent(tmp_path, channels=("Webhook",)):
    db=database(tmp_path,[sample(T-1,LAN,"link")])
    db.settings(dict(remote_enabled=True,quiet_start=0,quiet_end=0))
    db.set("alert_approvals",{k:T-1000 for k in channels})
    db.set("alerts",{"since":T-1000})
    return db


def incident(db,t=T,kind="internet",status="CONFIRMED FAILURE",rid="i1"):
    db.add_record("incident",t-1000,dict(id=rid,domain=kind,start_ms=t-1000,
        status=status,confirmed_ms=t,end_ms=t if status=="RECOVERED" else None,
        evidence=["PRIVATE-NOTE-DO-NOT-SEND"]),record_id=rid)


def tick(db,t):
    hb = db.get("heartbeat")
    db.set("heartbeat",{**hb,"time_ms":t})
    with db.transaction() as c:
        db.write(c,[sample(t-1,LAN,"link")])


def test_no_delivery_until_separate_approval_and_explicit_enablement(tmp_path):
    db=database(tmp_path,[sample(T,LAN,"link")])
    incident(db)
    send=MagicMock()
    alerts.process(db,T,send)
    db.settings({"remote_enabled":True})
    alerts.process(db,T,send)
    db.settings({"remote_enabled":False})
    db.set("alert_approvals",{"Heartbeat":T,"Email":T})
    alerts.process(db,T,send)
    send.assert_not_called()
    assert not db.get("alerts",{}).get("pending")


def test_one_notice_and_deduplication_no_private_evidence(tmp_path):
    db=consent(tmp_path)
    incident(db)
    incident(db,rid="i2")
    send=MagicMock()
    alerts.process(db,T,send)
    alerts.process(db,T+1,send)
    assert send.call_count==1 and "PRIVATE-NOTE" not in str(send.call_args)
    assert send.call_args.args[2]["type"]=="opening"
    assert db.get("alerts")["pending"]==[]


@pytest.mark.parametrize("mode",["other_network","prior_session","discovery_failure",
                                 "stale","vpn","no_consent","new_gateway","other_path"])
def test_no_delivery_from_stale_or_offsite_links(tmp_path,mode):
    db=consent(tmp_path,("Heartbeat","Telegram"))
    incident(db)
    r=sample(T, WLAN if mode=="other_path" else LAN, "link")
    if mode in ("other_network","other_path"):
        r["details"].update(site=False,site_state="WRONG_NETWORK")
    if mode=="discovery_failure":
        db.set("heartbeat",{**db.get("heartbeat"),"discovery_ok":False})
    if mode=="prior_session":
        db.set("heartbeat",{**db.get("heartbeat"),"session":"new"})
    if mode=="vpn":
        r["details"]["vpn_active"]=True
    if mode=="no_consent":
        db.settings({"site_confirmed":False})
    if mode=="new_gateway":
        db.settings({"expected_gateway":"192.168.99.1"})
    with db.transaction() as c:
        db.write(c,[r])
    send=MagicMock()
    alerts.process(db,T+8000 if mode=="stale" else T,send)
    send.assert_not_called()


def test_queued_retry_and_recovery(tmp_path):
    db=consent(tmp_path)
    incident(db)
    failed=MagicMock(side_effect=OSError("do not keep this secret"))
    alerts.process(db,T,failed)
    state=db.get("alerts")
    assert state["errors"]["Webhook"]=="OSError" and "secret" not in str(state)
    assert len(state["pending"])==1
    sent=MagicMock()
    tick(db,T+1000)
    alerts.process(db,T+1000,sent)
    sent.assert_not_called()
    later=T+3*MINUTE
    tick(db,later)
    alerts.process(db,later,sent)
    assert sent.call_count==1 and db.get("alerts")["pending"]==[]
    incident(db,t=later,status="RECOVERED")
    alerts.process(db,later,sent)
    assert sent.call_args.args[2]["type"]=="recovery"


def test_revoke_cancels_queued_notices(tmp_path):
    db=consent(tmp_path)
    incident(db)
    failed=MagicMock(side_effect=OSError)
    alerts.process(db,T,failed)
    assert db.get("alerts")["pending"]
    db.set("alert_approvals",{})
    alerts.process(db,T+2,failed)
    assert not db.get("alerts")["pending"] and failed.call_count==1


def test_heartbeat_only_never_receives_operational_messages(tmp_path):
    db=consent(tmp_path,("Heartbeat",))
    incident(db)
    send=MagicMock()
    alerts.process(db,T,send)
    tick(db,T+120000)
    alerts.process(db,T+120000,send)
    assert send.call_count==1 and send.call_args.args[2]["type"]=="heartbeat"
    tick(db,T+301000)
    alerts.process(db,T+301000,send)
    assert send.call_count==2 and not db.get("alerts")["pending"]


def test_notification_categories():
    assert alerts.transition({"status":"DEGRADED","start_ms":T-120000},T,True)=="warning"
    assert not alerts.transition({"status":"DEGRADED","start_ms":T-119999},T,True)
    assert not alerts.transition({"status":"DEGRADED","start_ms":T-200000},T,False)
    assert alerts.transition({"domain":"monitoring","status":"CONFIRMED FAILURE"},T,False)=="monitor"
    assert alerts.transition({"domain":"power","status":"RECOVERED","end_ms":T},T,False)=="monitor_ok"


def test_sarajevo_quiet_hours_roll_over_midnight_and_dst():
    def when(hour):
        return int(datetime(2026,10,25,hour,tzinfo=ZONE).timestamp()*1000)
    cfg=dict(quiet_start=22,quiet_end=8)
    assert alerts.quiet(cfg,when(23)) and alerts.quiet(cfg,when(2))
    assert not alerts.quiet(cfg,when(8)) and not alerts.quiet(cfg,when(16))
    assert not alerts.quiet(dict(quiet_start=2,quiet_end=2),when(2))


@pytest.mark.parametrize("url",["http://example.org","https://a:b@example.org",
                                 "https://example.org:8080","https://example.org/#x"])
def test_reject_insecure_urls(url):
    with pytest.raises(ValueError):
        alerts.validate_channel("Heartbeat",{"HTTPS URL":url,"Bearer token":"fixture"})


@pytest.mark.skipif(os.name!="nt",reason="Requires Windows user DPAPI")
def test_user_protected_credentials_not_in_plaintext(tmp_path):
    settings={"HTTPS URL":"https://example.org/alert", "Bearer token":"offline-credential-fixture"}
    alerts.save_channel(tmp_path,"Webhook",settings)
    assert alerts.load_channel(tmp_path,"Webhook")==settings
    assert b"offline-credential-fixture" not in alerts.vault_path(tmp_path,"Webhook").read_bytes()
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("channel",alerts.CHANNELS)
def test_transport_shapes_no_network(tmp_path,monkeypatch,channel):
    config={"HTTPS URL":"https://example.org/receive","Bearer token":"fixture",
            "Bot token":"123:fixture","Chat ID":"-987","From":"monitor@example.org",
            "To":"engineer@example.org","SMTP host":"example.org",
            "Username":"offline", "Password":"fixture"}
    monkeypatch.setattr(alerts,"load_channel",lambda *args:config)
    post=MagicMock(return_value=b'{"ok":true}')
    monkeypatch.setattr(alerts,"post",post)
    mail=MagicMock()
    mail.return_value.__enter__.return_value.send_message.return_value={}
    monkeypatch.setattr(alerts.smtplib,"SMTP_SSL",mail)
    notice={"ts":T,"type":"heartbeat" if channel=="Heartbeat" else "opening",
            "note":"never disclose me"}
    alerts.deliver(tmp_path,channel,notice)
    if channel=="Email":
        assert mail.call_args.kwargs["context"].check_hostname
        msg=mail.return_value.__enter__.return_value.send_message.call_args.args[0]
        assert "never disclose me" not in msg.get_content()
    else:
        assert post.call_args.args[0].startswith("https://")
        assert "never disclose me" not in str(post.call_args)
        if channel!="Telegram":
            assert set(post.call_args.args[1])=={"service","utc_ms","event"}
