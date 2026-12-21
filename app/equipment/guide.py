"""Operator guides: read-only collection steps and the maintenance-only cable test.

English first, Bosnian (Latin, ijekavian) second.  Menu names are quoted as
they appear in the vendor user guide (hardware.SOURCES['S3']).  No step asks
for, stores or displays a password; the operator signs in on the vendor page
themselves.
"""
from __future__ import annotations

SWITCH_READ = {
    "en": {
        "title": "Read TL-SG105E port statistics (read-only)",
        "steps": [
            "Open the switch's own web page in a browser on the monitoring PC and sign in yourself. VERA NOC never asks for or stores the switch password.",
            "Go to Monitoring > Port Statistics. Do NOT press Clear (it resets every counter) and do not change any setting.",
            "Press Refresh once, then note the time shown on this PC's clock — that is the observation time.",
            "Select the table from 'port 1' to the last value of 'port 5', copy it (Ctrl+C) and paste it into VERA NOC › Switch › Import › Paste. Alternatively take a screenshot (Win+Shift+S), save it, and use Screenshot OCR; or type the values in Manual.",
            "Check every value in the preview against the switch page, correct anything that differs, set the observation time, and save.",
            "Optional: Switching > Port Setting shows the negotiated speed/duplex in the 'Actual' column. If it differs from Link Status, add it to the note.",
            "If you pressed Clear, or the switch lost power or rebooted since the last reading, choose that under 'Before this reading'. Otherwise counters that go down are shown as an unexplained discontinuity.",
            "Take readings before and after a known problem when you can: a pair of readings bracketing an incident is what makes the counters comparable.",
        ],
        "notes": [
            "BadPkt counts frames larger than 1518 bytes, smaller than 64 bytes, or with a bad FCS; jumbo frames are counted as both Good and Bad. VERA therefore does not treat BadPkt as a CRC count (user guide p.43).",
            "The documented Port Statistics page shows packets, not bytes, so VERA derives no bandwidth.",
            "The documented System Info page shows no uptime; a reboot is only known if you record it.",
        ],
    },
    "bs": {
        "title": "Očitavanje statistike portova TL-SG105E (samo čitanje)",
        "steps": [
            "Na nadzornom računaru otvorite web stranicu preklopnika (switcha) i sami se prijavite. VERA NOC nikada ne traži niti čuva lozinku.",
            "Idite na Monitoring > Port Statistics. NE pritiskajte Clear (briše sve brojače) i ne mijenjajte nikakve postavke.",
            "Pritisnite Refresh jednom i zabilježite vrijeme na satu ovog računara — to je vrijeme očitanja.",
            "Označite tabelu od 'port 1' do posljednje vrijednosti za 'port 5', kopirajte (Ctrl+C) i zalijepite u VERA NOC › Switch › Import › Paste. Ili napravite snimak ekrana (Win+Shift+S), sačuvajte ga i koristite Screenshot OCR; ili unesite vrijednosti ručno.",
            "Provjerite svaku vrijednost u pregledu u odnosu na stranicu preklopnika, ispravite razlike, postavite vrijeme očitanja i sačuvajte.",
            "Po želji: Switching > Port Setting u koloni 'Actual' prikazuje dogovorenu brzinu/dupleks. Ako se razlikuje od Link Status, upišite to u napomenu.",
            "Ako ste pritisnuli Clear, ili je preklopnik ostao bez napajanja ili se ponovo pokrenuo od posljednjeg očitanja, odaberite to pod 'Prije ovog očitanja'. U suprotnom se brojači koji opadnu prikazuju kao neobjašnjen diskontinuitet.",
            "Kad god možete, očitajte prije i poslije poznatog problema: par očitanja oko incidenta omogućava poređenje brojača.",
        ],
        "notes": [
            "BadPkt broji okvire veće od 1518 bajta, manje od 64 bajta ili s neispravnim FCS; jumbo okviri se broje i kao Good i kao Bad. VERA zato BadPkt ne tretira kao CRC brojač (korisničko uputstvo str. 43).",
            "Dokumentovana stranica Port Statistics prikazuje pakete, ne bajte, pa VERA ne izračunava propusnost.",
            "Dokumentovana stranica System Info ne prikazuje vrijeme rada; ponovno pokretanje je poznato samo ako ga zabilježite.",
        ],
    },
}

CABLE_TEST = {
    "en": {
        "title": "Cable Test guide — maintenance window only (VERA never runs it)",
        "warning": "Run only when the restaurant is closed or the affected device may lose its connection. The user guide does not say whether the test interrupts the link, so VERA NOC treats it as disruptive. Never use 'Test All' during service: port 01 carries the whole site's uplink and port 03 carries this monitoring PC.",
        "steps": [
            "Agree a maintenance window and tell staff that the POS and this PC may briefly lose the network.",
            "Take a normal Port Statistics reading first (Import › Paste) so counters before the test are on record.",
            "On the switch web page go to Monitoring > Cable Test. Select one port and press Test (not Test All).",
            "Copy the row (Port, Test Result, Cable Fault Distance) and paste it in VERA's Cable test guide. Confirm the maintenance checkbox and choose Record result.",
            "Wait until the link is back, then take another Port Statistics reading.",
        ],
        "results": [
            ("Normal", "The cable is connected normally; distance shows the cable length."),
            ("Close (or Short)", "Short circuit from abnormal contact of wires; distance is to the fault."),
            ("Open", "No device at the other end or the connection is broken; distance is to the fault."),
            ("Crosstalk", "Impedance mismatch due to poor cable quality; distance is to the fault."),
        ],
        "notes": ["Result meanings quoted from the user guide p.46–47. 'Open' on an unused spare port is expected."],
    },
    "bs": {
        "title": "Vodič za test kabla — samo u periodu održavanja (VERA ga nikad ne pokreće)",
        "warning": "Pokrenite samo kada je restoran zatvoren ili uređaj smije izgubiti vezu. Uputstvo ne navodi da li test prekida vezu, pa ga VERA NOC smatra prekidnim. Nikada ne koristite 'Test All' tokom rada: port 01 nosi uplink cijele lokacije, a port 03 ovaj nadzorni računar.",
        "steps": [
            "Dogovorite period održavanja i obavijestite osoblje da POS i ovaj računar mogu kratko izgubiti mrežu.",
            "Prvo napravite obično očitanje Port Statistics (Import › Paste) da brojači prije testa budu zabilježeni.",
            "Na web stranici preklopnika idite na Monitoring > Cable Test. Odaberite jedan port i pritisnite Test (ne Test All).",
            "Kopirajte red (Port, Test Result, Cable Fault Distance) i zalijepite ga u VERA vodič za test kabla. Potvrdite polje za održavanje i odaberite Record result.",
            "Sačekajte da se veza vrati, zatim napravite novo očitanje Port Statistics.",
        ],
        "results": [
            ("Normal", "Kabl je normalno spojen; udaljenost pokazuje dužinu kabla."),
            ("Close (or Short)", "Kratki spoj zbog nepravilnog kontakta žica; udaljenost je do kvara."),
            ("Open", "Na drugom kraju nema uređaja ili je veza prekinuta; udaljenost je do kvara."),
            ("Crosstalk", "Neusklađenost impedanse zbog lošeg kvaliteta kabla; udaljenost je do kvara."),
        ],
        "notes": ["Značenja rezultata prema korisničkom uputstvu, str. 46–47. 'Open' na neiskorištenom rezervnom portu je očekivan."],
    },
}

ROUTER_READ = {
    "en": {
        "title": "Record Huawei HG8247U readings (authorised, read-only)",
        "steps": [
            "Only if you are authorised to view the router: open its status pages in a browser and sign in yourself. VERA NOC never asks for, stores or sends router credentials, and never connects to the router.",
            "Do not change, apply, restart or reset anything on the router.",
            "Copy the readings you can see — for example the optical page (Rx/Tx optical power, LOS, registration state), the WAN page (connection status, online duration), the LAN/Ethernet port page (LAN1, LAN2 link/speed) and device information (run time, CPU, memory, alarms).",
            "Paste into VERA NOC › Router › Paste readings, or save a screenshot and use Screenshot OCR. Note the observation time from this PC's clock.",
            "Review the preview. Serial numbers, MAC addresses, LOID, account names, passwords and addresses are discarded automatically; the WAN address is reduced to its class (private / CGNAT / public).",
            "If the router offers a log you are allowed to export, save it as a text file and use Import log. Log times come from the router's clock and are shown as unverified.",
        ],
        "notes": [
            "No optical-power or CPU thresholds are applied. If the router prints its own reference range, it is shown as the router's reference.",
            "Uptime and WAN session duration become a derived boot time and session start, accurate only to the observation time you enter.",
        ],
    },
    "bs": {
        "title": "Bilježenje očitanja Huawei HG8247U (ovlašteno, samo čitanje)",
        "steps": [
            "Samo ako ste ovlašteni da pregledate ruter: otvorite njegove statusne stranice u pregledniku i sami se prijavite. VERA NOC nikada ne traži, ne čuva i ne šalje pristupne podatke rutera i nikada se ne spaja na ruter.",
            "Ne mijenjajte, ne primjenjujte, ne restartujte i ne resetujte ništa na ruteru.",
            "Kopirajte očitanja koja vidite — npr. optičku stranicu (Rx/Tx optička snaga, LOS, stanje registracije), WAN stranicu (status veze, trajanje), stranicu LAN/Ethernet portova (LAN1, LAN2 veza/brzina) i informacije o uređaju (vrijeme rada, CPU, memorija, alarmi).",
            "Zalijepite u VERA NOC › Router › Paste readings, ili sačuvajte snimak ekrana i koristite Screenshot OCR. Zabilježite vrijeme očitanja sa sata ovog računara.",
            "Pregledajte prikaz. Serijski brojevi, MAC adrese, LOID, korisnička imena, lozinke i adrese se automatski odbacuju; WAN adresa se svodi na vrstu (privatna / CGNAT / javna).",
            "Ako ruter nudi zapis (log) koji smijete izvesti, sačuvajte ga kao tekstualnu datoteku i koristite Import log. Vremena u zapisu dolaze sa sata rutera i prikazuju se kao neprovjerena.",
        ],
        "notes": [
            "Ne primjenjuju se pragovi za optičku snagu ni CPU. Ako ruter sam ispiše referentni opseg, prikazuje se kao referenca rutera.",
            "Vrijeme rada i trajanje WAN sesije postaju izvedeno vrijeme pokretanja i početka sesije, tačni samo koliko i vrijeme očitanja koje unesete.",
        ],
    },
}


def to_html(guide: dict, lang: str = "en") -> str:
    """Render a guide as compact HTML for QTextBrowser (no external resources)."""
    g = guide.get(lang) or guide["en"]
    parts = [f"<h3 style='margin:0 0 8px 0'>{g['title']}</h3>"]
    if g.get("warning"):
        parts.append(f"<p style='color:#F5B84B;margin:0 0 8px 0'><b>⚠ {g['warning']}</b></p>")
    parts.append("<ol style='margin-left:-18px'>" + "".join(f"<li style='margin-bottom:5px'>{s}</li>" for s in g["steps"]) + "</ol>")
    if g.get("results"):
        rows = "".join(f"<tr><td style='padding:3px 10px 3px 0'><b>{a}</b></td><td style='padding:3px 0'>{b}</td></tr>"
                       for a, b in g["results"])
        parts.append(f"<table cellspacing='0'>{rows}</table>")
    if g.get("notes"):
        parts.append("".join(f"<p style='color:#A4B0C2;margin:6px 0 0 0'>{n}</p>" for n in g["notes"]))
    return "".join(parts)
