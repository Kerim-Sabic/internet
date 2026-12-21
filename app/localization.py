"""Translated display values. Raw observations and persisted codes stay unchanged."""
from __future__ import annotations

from .settings import STAFF, CHANGES

STAFF_BS = ("Narudžba nije uspjela", "POS se zamrznuo", "Nema kuhinjskog naloga",
            "Račun nije odštampan", "Problem s plaćanjem", "Nema interneta",
            "Problem s Wi-Fi mrežom osoblja", "Drugo")
CHANGES_BS = ("Ugrađen je upravljivi svič", "Postavljen je novi kabl od 25 m",
              "POS je prebačen s Wi-Fi veze na Ethernet", "Zamijenjen je kabl",
              "Zamijenjen je ruter", "Zamijenjena je pristupna tačka", "Intervencija operatera",
              "Promijenjene su DNS postavke", "Ažuriran je firmver", "Prekid napajanja",
              "Ostali radovi")
BS = {**dict(zip(STAFF, STAFF_BS, strict=True)), **dict(zip(CHANGES, CHANGES_BS, strict=True)),
      "CONFIRMED":"Potvrđeno", "STRONGLY SUPPORTED":"Jaki dokazi",
      "PLAUSIBLE":"Moguće", "WEAK EVIDENCE":"Slabi dokazi", "UNKNOWN":"Nepoznato",
      "HEALTHY":"Uredno", "OBSERVING":"Praćenje", "DEGRADED":"Otežan rad",
      "CONFIRMED FAILURE":"Potvrđen kvar", "RECOVERING":"Oporavak",
      "RECOVERED":"Oporavljeno", "INSUFFICIENT EVIDENCE":"Nedovoljno dokaza",
      "monitoring":"Nadzor", "power":"Napajanje", "internet":"Internet",
      "gateway":"Mrežni prolaz", "wan":"WAN", "device":"Uređaj", "system":"Sistem",
      "switch":"Svič", "router":"Ruter", "pos":"POS", "printer":"Štampač",
      "wifi":"Wi-Fi", "ethernet":"Ethernet", "wireless":"Bežična mreža",
      "local":"Lokalna mreža", "dns":"DNS", "https":"HTTPS", "vpn":"VPN",
      "optical":"Optička veza", "driver":"Upravljački program", "dhcp":"DHCP",
      "Review Monitoring health if gaps repeat.":"Ako se prekidi ponavljaju, provjerite stanje nadzora.",
      "Keep the laptop awake and on mains power while recording.":
        "Tokom snimanja ostavite računar uključen i priključen na električnu mrežu.",
      "Network state during the gap is unknown; it is not counted as downtime or uptime.":
        "Tokom prekida nadzora stanje mreže je nepoznato. To vrijeme se izuzima iz izračuna dostupnosti.",
      "A provider-side fault is not proven by these checks.":
        "Ove provjere ne dokazuju kvar kod operatera.",
      "No router WAN or optical reading recorded.":"Nema očitanja stanja WAN ili optičke veze s rutera.",
      "Both local gateways still reply.":"Lokalni mrežni prolazi i dalje odgovaraju na obje veze.",
      "Watching for confirmation.":"Čeka se potvrda dodatnim mjerenjem.",
}


def display(value, language):
    if language == "bs" and isinstance(value,str):
        return BS.get(value,value)
    return value


def title(item, language):
    return ((item.get("title_bs") if language=="bs" else None) or item.get("title") or "")
