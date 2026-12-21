"""English / Bosnian (Latin, ijekavian) text for the shell, overview and topology.

    tr(lang, "English text", **fmt)   the English text is the key, so anything missing stays English
    status(lang, text)                the fixed status vocabulary produced by app.history / app.model
    lang_of(view)                     'en' | 'bs' from view['language'] or view['settings']['language']

A key may carry a context prefix, "ctx|Text", when one English word needs two translations;
English output drops the prefix. Sentences written by the diagnosis layer (headline, diagnosis,
evidence, action) are shown as supplied: they are data, not interface text.
"""
from __future__ import annotations

LANGS = ("en", "bs")

BS: dict[str, str] = {
    # ---- navigation
    "Overview": "Pregled", "Infrastructure": "Infrastruktura", "Business": "Poslovanje",
    "Intelligence": "Uvidi", "System": "Sistem",
    "Topology": "Topologija", "Incidents": "Incidenti", "Replay": "Reprodukcija", "Ethernet": "Ethernet",
    "Wi-Fi": "Wi-Fi", "Switch": "Switch", "Router": "Ruter", "DNS": "DNS", "Devices": "Uređaji",
    "Operations": "Operacije", "Staff reports": "Prijave osoblja", "Changes": "Promjene",
    "Analytics": "Analitika", "Reliability": "Pouzdanost", "Reports": "Izvještaji", "Health": "Stanje sistema",
    "Settings": "Postavke", "Verification": "Verifikacija", "Raw data": "Sirovi podaci",
    "Collapse sidebar  (Ctrl+B)": "Skupi bočnu traku  (Ctrl+B)",
    "Expand sidebar  (Ctrl+B)": "Proširi bočnu traku  (Ctrl+B)",
    "Toggle sidebar": "Prikaži ili sakrij bočnu traku",
    # ---- top bar
    "Site settings": "Postavke lokacije", "No data yet": "Još nema podataka",
    "Live updates paused": "Prikaz uživo pauziran", "chip|Paused": "Pauzirano",
    "The screen is frozen; recording continues in the background. Click to resume.":
        "Prikaz je zamrznut; snimanje se nastavlja u pozadini. Kliknite za nastavak.",
    "Local time in Sarajevo (Europe/Sarajevo)": "Lokalno vrijeme u Sarajevu (Europe/Sarajevo)",
    "Recording": "Snimanje", "Not recording": "Ne snima", "Recording —": "Snimanje —",
    "Recording controls": "Kontrole snimanja", "Search": "Pretraga", "Search and commands": "Pretraga i naredbe",
    "Command palette  (Ctrl+K)": "Paleta naredbi  (Ctrl+K)", "Export": "Izvoz",
    "Export data  (Ctrl+E)": "Izvoz podataka  (Ctrl+E)", "Report a problem": "Prijavi problem",
    "Report": "Prijavi",
    "Record what staff noticed  (Ctrl+Shift+R)": "Zabilježite šta je osoblje primijetilo  (Ctrl+Shift+R)",
    "Recording state unknown": "Stanje snimanja nepoznato", "Database not checked": "Baza nije provjerena",
    "Database OK": "Baza u redu", "Database unavailable": "Baza nedostupna",
    # ---- sub bar
    "Custom": "Prilagođeno", "Custom time range": "Prilagođeni period",
    "Choose an exact time window (Sarajevo time)": "Odaberite tačan period (vrijeme u Sarajevu)",
    "Manager": "Menadžer", "Engineer": "Inženjer",
    "Large, simple status  (Ctrl+M)": "Velik, jednostavan prikaz  (Ctrl+M)",
    "Full detail  (Ctrl+M)": "Svi detalji  (Ctrl+M)",
    "Show the last {k}  (Alt+{n})": "Prikaži posljednjih {k}  (Alt+{n})",
    # ---- recording menu and palette
    "Start recording": "Pokreni snimanje", "Stop recording": "Zaustavi snimanje",
    "Pause live updates": "Pauziraj prikaz uživo", "Resume live updates": "Nastavi prikaz uživo",
    "Run diagnostics": "Pokreni dijagnostiku", "Go to {page}": "Idi na: {page}",
    "Navigate": "Navigacija", "Time range": "Period", "Action": "Radnja", "View": "Prikaz", "Help": "Pomoć",
    "Show last {k}": "Prikaži posljednjih {k}", "Custom time range…": "Prilagođeni period…",
    "Export data": "Izvoz podataka", "Today's summary": "Današnji sažetak",
    "Manager mode": "Menadžerski prikaz", "Engineer mode": "Inženjerski prikaz",
    "Keyboard shortcuts": "Prečice na tastaturi",
    "Go to a page, change range, report a problem…": "Idite na stranicu, promijenite period, prijavite problem…",
    "↑ ↓ to move   ·   Enter to run   ·   Esc to close": "↑ ↓ kretanje   ·   Enter pokreće   ·   Esc zatvara",
    "Command palette": "Paleta naredbi", "Last {k}": "Posljednjih {k}",
    "Manager / engineer mode": "Menadžerski / inženjerski prikaz",
    "{page} is not available in this build": "{page} nije dostupno u ovoj verziji",
    # ---- custom range dialog
    "Times are Sarajevo local time (Europe/Sarajevo).": "Vremena su po lokalnom vremenu u Sarajevu (Europe/Sarajevo).",
    "From": "Od", "To": "Do", "Today": "Danas", "Yesterday": "Jučer", "Last 2 hours": "Posljednja 2 sata",
    "The end must be after the start.": "Kraj mora biti poslije početka.",
    "The window starts in the future.": "Period počinje u budućnosti.",
    "Cancel": "Odustani", "Apply": "Primijeni", "Close": "Zatvori",
    # ---- overview metrics
    "Network": "Mreža", "POS": "POS", "Availability": "Dostupnost", "Coverage": "Pokrivenost", "Loss": "Gubitak",
    "Internet RTT": "Internet RTT", "Active incidents": "Aktivni incidenti", "Last outage": "Zadnji prekid",
    "Overall condition": "Ukupno stanje", "Till / payments": "Kasa / plaćanja", "Not measured": "Nije mjereno",
    "Of measured time": "Mjerenog vremena", "Time with data": "Vrijeme s podacima",
    "Packets lost": "Izgubljeni paketi", "To the Internet": "Do interneta", "Open now": "Trenutno otvoreni",
    "In recorded data": "U zapisima", "None": "Nema",
    "Share of measured time the service was usable": "Udio mjerenog vremena u kojem je usluga bila upotrebljiva",
    "Share of the range actually measured. Gaps are unknown, not outages.":
        "Udio perioda koji je stvarno mjeren. Praznine su nepoznate, a ne prekidi.",
    "Start of the most recent confirmed outage (Sarajevo time)":
        "Početak posljednjeg potvrđenog prekida (vrijeme u Sarajevu)",
    "{d}d {h}h ago": "prije {d}d {h}h", "{h}h {m}m ago": "prije {h}h {m}m", "{m}m ago": "prije {m} min",
    "just now": "upravo sada",
    # ---- overview cards
    "Planned layout": "Planirani raspored", "Cabling confirmed": "Kabliranje potvrđeno",
    "{n}/{m} links confirmed": "{n}/{m} veza potvrđeno", "Open": "Otvori",
    "Open the full topology": "Otvori cijelu topologiju", "Details": "Detalji", "Close inspector": "Zatvori",
    "Diagnosis": "Dijagnoza", "Open incidents": "Otvori incidente", "Affected": "Pogođeno",
    "Next action": "Sljedeći korak", "Evidence": "Dokazi", "Not yet known": "Još nepoznato",
    "Show all": "Prikaži sve", "Show all (+{n})": "Prikaži sve (+{n})", "Show less": "Prikaži manje",
    "{level} confidence": "Pouzdanost: {level}",
    "No measurements in this range yet": "U ovom periodu još nema mjerenja",
    "Nothing is concluded until verified checks arrive. Gaps in recording are shown as unknown, never as outages.":
        "Ništa se ne zaključuje dok ne stignu verifikovane provjere. Praznine u snimanju prikazuju se kao "
        "nepoznato, nikada kao prekid.",
    "Ethernet vs Wi-Fi": "Ethernet i Wi-Fi", "Recent": "Nedavno", "Timeline": "Vremenska linija",
    "In range": "U periodu", "View all": "Prikaži sve", "Recent incidents": "Nedavni incidenti",
    "No incidents in the record.": "Nema zabilježenih incidenata.",
    "No staff reports yet. Use “Report a problem” when staff notice something.":
        "Još nema prijava osoblja. Koristite „Prijavi problem” kada osoblje nešto primijeti.",
    "No changes logged.": "Nema zabilježenih promjena.", " · ongoing": " · u toku", "Incident": "Incident",
    "Record": "Zapis",
    # ---- path panels
    "Site check": "Provjera lokacije", "Adapter check": "Provjera adaptera", "Adapter": "Adapter",
    "Address": "Adresa", "Gateway": "Gateway", "DNS servers": "DNS serveri", "DHCP server": "DHCP server",
    "Link speed": "Brzina veze", "MTU": "MTU", "VPN active": "VPN aktivan", "SSID": "SSID", "BSSID": "BSSID",
    "Signal": "Signal", "Quality": "Kvalitet", "Channel": "Kanal", "IPv6 gateway": "IPv6 gateway",
    "Gateway RTT": "Gateway RTT", "DNS time": "DNS vrijeme", "Observed": "Mjereno", "field|Unknown": "Nepoznato",
    "Down": "U prekidu", "HTTPS": "HTTPS", "Probe source": "Izvor provjere", "Last sample": "Zadnji uzorak",
    "Wi-Fi signal": "Wi-Fi signal", "Throughput": "Protok", "Yes": "Da", "No": "Ne",
    "{n} s ago": "prije {n} s", "{n} min ago": "prije {n} min",
    "No adapter of this type has reported yet.": "Nijedan adapter ove vrste se još nije javio.",
    "No {path} adapter is present on this PC, so nothing is measured on this path. That is not an outage.":
        "Na ovom računaru nema {path} adaptera, pa se na ovoj putanji ništa ne mjeri. To nije prekid.",
    "Not present": "Nije prisutan", "No adapter data": "Nema podataka o adapteru",
    # ---- manager mode
    "Waiting for the first measurements": "Čeka se na prva mjerenja", "POS / till": "POS / kasa",
    "Receipt printers": "Štampači računa", "No check has reported yet": "Nijedna provjera se još nije javila",
    "Response {value}": "Odziv {value}", "This PC has no Wi-Fi adapter": "Nema Wi-Fi adaptera",
    "Connected to {ssid}": "Povezano na {ssid}", "Connected": "Povezano",
    "This PC's Wi-Fi check": "Wi-Fi provjera ovog računara",
    "No Wi-Fi adapter reported": "Wi-Fi adapter nije prijavljen", "status|Recording": "Snima se",
    "For {duration}": "Već {duration}",
    "Still recording · screen updates paused": "Snimanje traje · prikaz pauziran", "Stopped": "Zaustavljeno",
    "Nothing is being recorded": "Ništa se ne snima", "Unknown": "Nepoznato",
    "Updated {time} Sarajevo time": "Ažurirano u {time}, vrijeme u Sarajevu",
    # ---- topology
    "Internet": "Internet", "Existing switch": "Postojeći switch", "Access points": "Pristupne tačke",
    "POS terminal": "POS terminal", "Surface dock": "Surface dock", "VERA laptop": "VERA laptop",
    "APs": "AP", "Printers": "Štampači", "Dock": "Dock", "Laptop": "Laptop", "Huawei": "Huawei",
    "ISP uplink": "Veza ka ISP-u", "ISP": "ISP", "ISP ONT / router": "ISP ONT / ruter",
    "ONT / router": "ONT / ruter", "On LAN1": "Na LAN1", "25 m CAT6 run": "25 m CAT6 kabl",
    "Restaurant Wi-Fi": "Wi-Fi restorana", "Kitchen / bar": "Kuhinja / šank", "Receipt": "Računi", "Till": "Kasa",
    "Ethernet adapter": "Ethernet adapter", "This PC": "Ovaj računar",
    "Verified traffic": "Verifikovan saobraćaj", "Planned, not verified": "Planirano, nije verifikovano",
    "Verified failing": "Verifikovan kvar", "Vera Italia · planned cabling": "Vera Italia · planirano kabliranje",
    "Planned cabling": "Planirano kabliranje",
    "On site · live checks overlaid": "Na lokaciji · provjere uživo prikazane",
    "Outside site · nothing here is verified": "Izvan lokacije · ovdje ništa nije verifikovano",
    "Site not confirmed · planned only": "Lokacija nije potvrđena · samo plan",
    "On site: live, verified checks from this PC are drawn over the planned layout. A solid line means traffic "
    "was proven to cross it.":
        "Na lokaciji: verifikovane provjere uživo s ovog računara crtaju se preko planiranog rasporeda. Puna "
        "linija znači da je dokazano da saobraćaj prolazi tom vezom.",
    "This PC is on a different network, so no restaurant device or cable can be verified from here. Any figures "
    "describe this PC's current network only.":
        "Ovaj računar je na drugoj mreži, pa se odavde ne može verifikovati nijedan uređaj ni kabl u restoranu. "
        "Sve vrijednosti opisuju samo trenutnu mrežu ovog računara.",
    "The restaurant network has not been confirmed, so the layout is shown as planned and nothing on it is "
    "marked verified.":
        "Mreža restorana nije potvrđena, pa je raspored prikazan kao plan i ništa na njemu nije označeno kao "
        "verifikovano.",
    "Planned link. No live evidence for it from this PC.": "Planirana veza. S ovog računara nema dokaza uživo.",
    "{path} probes from this PC reached the gateway with a verified source binding.":
        "{path} provjere s ovog računara stigle su do gatewaya uz verifikovano vezivanje izvora.",
    "{path} is bound and verified but the gateway did not answer. The failing hop on this path is not localised.":
        "{path} je vezan i verifikovan, ali gateway nije odgovorio. Neispravan skok na ovoj putanji nije lociran.",
    "Verified Internet checks succeeded via {paths}.": "Verifikovane internet provjere uspjele su preko: {paths}.",
    "Gateway answers but Internet checks fail: the fault is beyond the gateway.":
        "Gateway odgovara, ali internet provjere ne uspijevaju: kvar je iza gatewaya.",
    "{device} probe succeeded with a verified source binding {when}.":
        "{device}: provjera je uspjela uz verifikovano vezivanje izvora, {when}.",
    "Verified {device} probes are failing; the device or its cable may be down.":
        "{device}: verifikovane provjere ne uspijevaju; uređaj ili njegov kabl možda ne radi.",
    "The {device} replied to this PC. The probe's source binding is only partially verified, so the link stays "
    "planned.":
        "{device} je odgovorio ovom računaru. Vezivanje izvora provjere je samo djelimično verifikovano, pa veza "
        "ostaje planirana.",
    "printer": "štampač", "Printer": "Štampač",
    "Measured from this PC's current network, not from the restaurant line.":
        "Mjereno s trenutne mreže ovog računara, a ne s linije restorana.",
    "On a different network": "Na drugoj mreži", "Other network": "Druga mreža",
    "Verified on Ethernet + Wi-Fi": "Verifikovano na Ethernet + Wi-Fi", "Both verified": "Obje verifikovane",
    "Verified on {path}": "Verifikovano: {path}", "Adapters found, not verified": "Adapteri nađeni, nisu verifikovani",
    "Not measured here": "Ovdje nije mjereno", "Gateway answers": "Gateway odgovara", "Answers": "Odgovara",
    "Gateway not answering": "Gateway ne odgovara", "Carrying this PC's Wi-Fi": "Prenosi Wi-Fi ovog računara",
    "In path": "Na putanji", "Carrying {path} traffic": "Prenosi {path} saobraćaj",
    "{path} path failing": "{path} putanja ne radi", "Path failing": "Putanja ne radi",
    "Gateway via {path}": "Gateway preko: {path}", "Response": "Odziv", "Last probe": "Zadnja provjera",
    "Source binding": "Vezivanje izvora",
    "Select a device or link": "Odaberite uređaj ili vezu",
    "Click the map, or focus it and use the arrow keys.": "Kliknite na mapu ili je fokusirajte i koristite strelice.",
    "Layout": "Raspored", "Site": "Lokacija", "On site": "Na lokaciji", "Not confirmed": "Nije potvrđeno",
    "Planned · not physically confirmed": "Planirano · nije fizički potvrđeno",
    "Cabling confirmed on site": "Kabliranje potvrđeno na lokaciji",
    "{n} of {m} links confirmed on site": "{n} od {m} veza potvrđeno na lokaciji",
    "Open {page}": "Otvori: {page}", "Medium": "Medij", "Carries": "Prenosi", "Device traffic": "Saobraćaj uređaja",
    "Link id": "ID veze", "Traffic verified": "Saobraćaj verifikovan",
    "Planned · not verified": "Planirano · nije verifikovano", "configured": "podešeno", "Device": "Uređaj",
    "ISP fibre": "ISP optika", "Existing cabling": "Postojeće kabliranje", "Patch cable": "Patch kabl",
    "Wireless": "Bežično", "25 m CAT6 · TL-SG105E port 1": "25 m CAT6 · TL-SG105E port 1",
    "Patch cable · TL-SG105E port 2": "Patch kabl · TL-SG105E port 2",
    "Patch cable · TL-SG105E port 3": "Patch kabl · TL-SG105E port 3",
    "Inspector": "Inspektor", "Waiting for data": "Čeka se na podatke",
    "Updated {time} Sarajevo": "Ažurirano u {time}, Sarajevo",
    "Internet → Huawei HG8247U → LAN1: existing switch, access points, receipt printers · LAN2: 25 m CAT6 → "
    "TL-SG105E → POS and the Surface Ethernet dock":
        "Internet → Huawei HG8247U → LAN1: postojeći switch, pristupne tačke, štampači računa · LAN2: 25 m CAT6 → "
        "TL-SG105E → POS i Surface Ethernet dock",
    "Site topology map": "Mapa topologije lokacije",
}

# Fixed status vocabulary from the model / history layer (matched case-insensitively, '_' as space).
STATUS_BS: dict[str, str] = {
    "working": "Radi", "outside site": "Izvan lokacije", "local only": "Samo lokalno", "observing": "Posmatranje",
    "paused": "Pauzirano", "no active link": "Nema aktivne veze", "check routes": "Provjerite rute",
    "verify site": "Potvrdite lokaciju", "incident": "Incident", "recovering": "Oporavak", "degraded": "Otežano",
    "healthy": "Ispravno", "outage": "Prekid", "online": "Na mreži", "offline": "Van mreže",
    "unconfirmed": "Nepotvrđeno", "reachable": "Dostupno", "replied": "Odgovorio", "no reply": "Nema odgovora",
    "unverified": "Neverifikovano", "not tested": "Nije testirano", "checks failed": "Provjere neuspješne",
    "passed": "Prošlo", "check results": "Provjerite rezultate", "not measured": "Nije mjereno",
    "unknown": "Nepoznato", "usb · outside network": "USB · izvan mreže",
    # app.model.STATES
    "verified": "Verifikovano", "partially verified": "Djelimično verifikovano", "disconnected": "Nije povezano",
    "no address": "Bez adrese", "self assigned address": "Samododijeljena adresa", "no gateway": "Bez gatewaya",
    "wrong network": "Pogrešna mreža", "vpn interference": "VPN smetnja", "adapter disabled": "Adapter onemogućen",
    "insufficient permissions": "Nedovoljna prava", "initializing": "Pokretanje",
    # confidence
    "confirmed": "Potvrđeno", "high": "Visoka", "medium": "Srednja", "low": "Niska", "likely": "Vjerovatno",
}


def lang_of(view) -> str:
    """Language of a view: view['language'], else view['settings']['language'], else English."""
    if not isinstance(view, dict):
        return "en"
    settings = view.get("settings")
    lang = view.get("language") or (settings.get("language") if isinstance(settings, dict) else None)
    return lang if lang in LANGS else "en"


def tr(lang: str, text: str, **fmt) -> str:
    """Interface text in ``lang``. Unknown keys and unknown languages fall back to English."""
    out = BS.get(text) if lang == "bs" else None
    if out is None:
        out = text.split("|", 1)[1] if "|" in text and " " not in text.split("|", 1)[0] else text
    if fmt:
        try:
            return out.format(**fmt)
        except (KeyError, IndexError, ValueError):
            return out
    return out


def status(lang: str, text) -> str:
    """A status word as shown: translated when it is part of the fixed vocabulary, else unchanged."""
    s = "" if text is None else str(text)
    if lang != "bs" or not s:
        return s
    return STATUS_BS.get(s.strip().lower().replace("_", " "), s)


def state_text(lang: str, value) -> str:
    """Enum-like states (VERIFIED, WRONG_NETWORK, ...) in sentence case, localised."""
    s = str(value or "").replace("_", " ").strip()
    if not s:
        return ""
    nice = s.capitalize()
    return status(lang, nice) if lang == "bs" else nice
