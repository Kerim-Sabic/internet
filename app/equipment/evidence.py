"""Combine switch and router evidence into one timeline and correlate incidents.

Equipment evidence is sparse (a person takes a reading now and then), so an
observed change is placed in the *window* between the two readings that show
it, never at a guessed instant.  Correlation reports what overlaps an incident
and how far apart things are; it does not apply hidden tolerances.
"""
from __future__ import annotations

from . import router as rt
from . import switch as sw
from .common import age_text, local_text, relative_text
from .hardware import port_plan


def switch_events(analysis: dict, settings: dict | None = None) -> list[dict]:
    plan = {p["port"]: p for p in port_plan(settings)}
    out = []
    for rec in analysis["snapshots"]:
        d = rec["data"]
        up = sum(1 for p in d["ports"] if p.get("link") == "up")
        out.append({"ts_ms": d["observed_ms"], "plane": "forwarding", "severity": "neutral",
                    "title": f"Switch snapshot ({up}/{len(d['ports'])} ports up)", "source": d.get("source"),
                    "kind": "snapshot"})
    for e in analysis["events"]:
        role = plan.get(e["port"], {}).get("role", "") if e.get("port") else ""
        name = f"Port {e['port']:02d} {role}".strip() if e.get("port") else "Switch"
        if e["kind"] == "link":
            out.append({"ts_ms": e["end_ms"], "start_ms": e["start_ms"], "plane": "local",
                        "severity": "critical" if e["to"] == "down" else "ok",
                        "title": f"{name}: link {e['from']} → {e['to']} (between readings)", "kind": "link", "port": e["port"]})
        elif e["kind"] == "speed":
            out.append({"ts_ms": e["end_ms"], "start_ms": e["start_ms"], "plane": "local", "severity": "warning",
                        "title": f"{name}: {e['text']}", "kind": "speed", "port": e["port"]})
        elif e["kind"] == "errors":
            out.append({"ts_ms": e["end_ms"], "start_ms": e["start_ms"], "plane": "forwarding", "severity": "warning",
                        "title": f"{name}: +{e['count']:,} BadPkt (Tx+Rx) between readings", "kind": "errors", "port": e["port"]})
        elif e["kind"] == "discontinuity":
            out.append({"ts_ms": e["end_ms"], "start_ms": e["start_ms"], "plane": "management", "severity": "warning",
                        "title": "Counter discontinuity: " + e["type"].replace("_", " "), "detail": e["text"], "kind": "discontinuity"})
        else:
            out.append({"ts_ms": e["start_ms"], "plane": "management", "severity": "info",
                        "title": e["text"], "kind": e["kind"]})
    return out


def timeline(switch_records: list[dict], router_records: list[dict], settings: dict | None = None,
             switch_analysis: dict | None = None) -> list[dict]:
    a = switch_analysis or sw.analyze(switch_records)
    items = switch_events(a, settings) + [dict(e, device="router") for e in rt.events(router_records)]
    for e in items:
        e.setdefault("device", "switch")
    items.sort(key=lambda e: (e.get("start_ms") or e["ts_ms"], e["ts_ms"]))
    return items


def _bracket(snaps: list[dict], t: int) -> tuple[dict | None, dict | None]:
    before = after = None
    for rec in snaps:
        ts = rec["data"]["observed_ms"]
        if ts <= t:
            before = rec
        elif after is None:
            after = rec
    return before, after


def correlate(incident: dict, switch_analysis: dict, router_records: list[dict],
              log_window_ms: int = 3_600_000) -> dict:
    """Evidence around one incident (dict with start_ms, end_ms|None, title).

    Router log lines are listed when within log_window_ms of the incident (the
    window is stated in the output); derived router times are always listed with
    their distance from the incident start.
    """
    start = incident.get("start_ms")
    end = incident.get("end_ms")
    if start is None:
        return {"lines": ["Incident has no start time."], "covered": False}
    lines: list[str] = []
    snaps = switch_analysis["snapshots"]
    before, _ = _bracket(snaps, start)
    after = None
    stop = end if end is not None else start
    for rec in snaps:
        if rec["data"]["observed_ms"] >= stop:
            after = rec
            break
    covered = bool(before and after)
    if not snaps:
        lines.append("No switch snapshots recorded: switch evidence is missing for this incident.")
    elif not covered:
        side = "before the start" if not before else "after the end"
        lines.append(f"No switch snapshot {side}: the incident is not bracketed, so switch counters cannot be compared across it.")
    else:
        between = [r["data"] for r in switch_analysis["chain"]
                   if before["data"]["observed_ms"] < r["data"].get("observed_ms", 0) < after["data"]["observed_ms"]
                   and not sw.is_snapshot(r["data"])]
        cmp = sw.compare(before["data"], after["data"], between)
        span = after["data"]["observed_ms"] - before["data"]["observed_ms"]
        lines.append(f"Switch readings bracket the incident: {local_text(before['data']['observed_ms'])} → "
                     f"{local_text(after['data']['observed_ms'])} (window {age_text(span)}).")
        if cmp["discontinuity"]:
            lines.append(cmp["discontinuity_text"])
        for row in cmp["ports"]:
            if row["error_delta"]:
                lines.append(f"Port {row['port']:02d}: +{row['error_delta']:,} BadPkt within the window "
                             "(BadPkt includes oversize/undersize/FCS; exact time inside the window unknown).")
            if row["link_changed"]:
                lines.append(f"Port {row['port']:02d}: link {row['link_a']} → {row['link_b']} within the window.")
        if not any(r["error_delta"] or r["link_changed"] for r in cmp["ports"]) and not cmp["discontinuity"]:
            lines.append("No BadPkt increase and no link change between the bracketing readings.")
    for e in rt.events(router_records):
        if e["plane"] in ("management", "wan") and e.get("derived"):
            t = e["ts_ms"]
            inside = start <= t <= (end if end is not None else t)
            where = "inside the incident" if inside else relative_text(t, start) + " the incident start"
            lines.append(f"{e['title']} at {local_text(t)} — {where}"
                         " (derived from an operator observation time; seconds-level precision at best).")
        elif e.get("router_clock") and start - log_window_ms <= e["ts_ms"] <= (end or start) + log_window_ms:
            lines.append(f"Router log within ±{age_text(log_window_ms)} (router clock, unverified): "
                         f"{local_text(e['ts_ms'])} {e['title']}")
        elif e["plane"] == "optical" and e["title"].startswith("LOS alarm") and \
                start <= e["ts_ms"] <= (end if end is not None else e["ts_ms"]):
            lines.append(f"Router: LOS alarm reported at {local_text(e['ts_ms'])}, inside the incident.")
    return {"lines": lines[:40], "covered": covered}
