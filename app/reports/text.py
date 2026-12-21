"""Bilingual wording and number/time formatting for reports.

English is primary; Bosnian is Latin script, ijekavian. Every visible label in a report
comes from STRINGS so both languages stay complete (tests check key parity).
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

ZONE = ZoneInfo("Europe/Sarajevo")
ZONE_NAME = "Europe/Sarajevo"

STRINGS: dict[str, tuple[str, str]] = {
    # report titles
    "title.management": ("Network service summary", "Sažetak stanja mreže za upravu"),
    "title.technical": ("Technical network report", "Tehnički izvještaj o mreži"),
    "title.hourly": ("Hourly report", "Izvještaj po satima"),
    "title.weekly": ("Weekly report", "Sedmični izvještaj"),
    "title.incident": ("Incident report", "Izvještaj o incidentu"),
    "title.isp": ("Request for investigation of Internet service",
                  "Zahtjev za provjeru internetske usluge"),
    "title.intervention": ("Intervention review", "Pregled intervencije"),
    "title.staff": ("Staff reports reconstruction", "Rekonstrukcija prijava osoblja"),
    # common
    "private": ("Private · generated locally · not shared automatically",
                "Povjerljivo · izrađeno lokalno · ne dijeli se automatski"),
    "page": ("Page", "Stranica"),
    "period": ("Period", "Period"),
    "generated": ("Generated", "Izrađeno"),
    "timezone": ("Times in Europe/Sarajevo local time with UTC offset",
                 "Vremena su po lokalnom vremenu Europe/Sarajevo s pomakom od UTC"),
    "site": ("Site", "Lokacija"),
    "not_measured": ("not measured", "nije izmjereno"),
    "none": ("none", "nema"),
    "yes": ("yes", "da"),
    "no": ("no", "ne"),
    "ongoing": ("ongoing", "u toku"),
    "unknown": ("unknown", "nepoznato"),
    "Ethernet": ("Ethernet (wired)", "Ethernet (žičana)"),
    "Wi-Fi": ("Wi-Fi (wireless)", "Wi-Fi (bežična)"),
    "path": ("Connection", "Veza"),
    "both": ("Both connections", "Obje veze"),
    # KPI
    "kpi.availability": ("Internet availability", "Dostupnost interneta"),
    "kpi.coverage": ("Measurement coverage", "Pokrivenost mjerenjem"),
    "kpi.downtime": ("Confirmed downtime", "Potvrđeni prekid"),
    "kpi.incidents": ("Incidents", "Incidenti"),
    "kpi.trading": ("in trading hours", "u radnom vremenu"),
    "kpi.of_measured": ("of measured time", "od izmjerenog vremena"),
    "kpi.of_period": ("of the period", "od perioda"),
    "kpi.open": ("open", "otvoreno"),
    # sections
    "sec.summary": ("Summary", "Sažetak"),
    "sec.impact": ("Operational impact", "Uticaj na rad"),
    "sec.actions": ("Recommended actions", "Preporučene radnje"),
    "sec.timeline": ("Availability timeline", "Vremenska linija dostupnosti"),
    "sec.incidents": ("Incidents", "Incidenti"),
    "sec.comparison": ("Wired and wireless comparison", "Poređenje žičane i bežične veze"),
    "sec.checks": ("Checks by type", "Provjere po vrsti"),
    "sec.wifi": ("Wi-Fi radio", "Wi-Fi radio"),
    "sec.switch": ("Switch and router", "Preklopnik (switch) i ruter"),
    "sec.events": ("Windows events", "Windows događaji"),
    "sec.health": ("Monitoring health and gaps", "Stanje nadzora i praznine"),
    "sec.limitations": ("Limitations", "Ograničenja"),
    "sec.outages": ("Confirmed Internet interruptions", "Potvrđeni prekidi interneta"),
    "sec.hourly": ("Hour by hour", "Sat po sat"),
    "sec.daily": ("Day by day", "Dan po dan"),
    "sec.heat": ("Downtime by weekday and hour", "Prekidi po danu u sedmici i satu"),
    "sec.evidence": ("Evidence", "Dokazi"),
    "sec.missing": ("Missing evidence", "Nedostajući dokazi"),
    "sec.contradictions": ("Evidence against this explanation", "Dokazi protiv ovog objašnjenja"),
    "sec.alternatives": ("Alternative explanations", "Druga moguća objašnjenja"),
    "sec.next_test": ("Next check", "Sljedeća provjera"),
    "th.confirmed_at": ("Failure confirmed", "Kvar potvrđen"),
    "th.restored_at": ("Recovery confirmed", "Oporavak potvrđen"),
    "th.start_margin": ("Start uncertainty", "Neizvjesnost početka"),
    "th.end_margin": ("End uncertainty", "Neizvjesnost završetka"),
    "th.unknown_duration": ("Time without evidence", "Vrijeme bez mjerenja"),
    "sec.request": ("Request", "Zahtjev"),
    "sec.method": ("How this was measured", "Kako je mjereno"),
    "sec.staff": ("Staff reports and measurements (±5 min)", "Prijave osoblja i mjerenja (±5 min)"),
    "sec.before_after": ("Before and after", "Prije i poslije"),
    "sec.interventions": ("Interventions in the period", "Intervencije u periodu"),
    "sec.gaps": ("Periods without measurements", "Periodi bez mjerenja"),
    "sec.equipment": ("Equipment observations", "Zapažanja o opremi"),
    # table headers
    "th.metric": ("Metric", "Pokazatelj"),
    "th.start": ("Start", "Početak"),
    "th.end": ("End", "Kraj"),
    "th.duration": ("Duration", "Trajanje"),
    "th.title": ("Title", "Naziv"),
    "th.status": ("Status", "Status"),
    "th.confidence": ("Confidence", "Pouzdanost"),
    "th.paths": ("Connections", "Veze"),
    "th.domain": ("Area", "Oblast"),
    "th.kind": ("Check", "Provjera"),
    "th.checks": ("Checks", "Provjere"),
    "th.success": ("Success", "Uspjeh"),
    "th.failed": ("Failed", "Neuspjelo"),
    "th.unknown": ("Unknown", "Nepoznato"),
    "th.latency": ("Latency avg / max", "Kašnjenje prosj. / maks."),
    "th.p": ("p50 / p95", "p50 / p95"),
    "th.hour": ("Hour", "Sat"),
    "th.day": ("Day", "Dan"),
    "th.availability": ("Availability", "Dostupnost"),
    "th.coverage": ("Coverage", "Pokrivenost"),
    "th.downtime": ("Downtime", "Prekid"),
    "th.gateway": ("Gateway", "Mrežni prolaz"),
    "th.internet_ms": ("Internet ms", "Internet ms"),
    "th.loss": ("Gateway loss", "Gubitak do prolaza"),
    "th.time": ("Time", "Vrijeme"),
    "th.utc": ("UTC", "UTC"),
    "th.report": ("Report", "Prijava"),
    "th.measured": ("Measured within ±5 min", "Izmjereno unutar ±5 min"),
    "th.count": ("Count", "Broj"),
    "th.provider": ("Source", "Izvor"),
    "th.event_id": ("Event ID", "ID događaja"),
    "th.category": ("Category", "Kategorija"),
    "th.before": ("Before", "Prije"),
    "th.after": ("After", "Poslije"),
    "th.change": ("Change", "Promjena"),
    "th.value": ("Value", "Vrijednost"),
    "th.direct": ("Independent destinations", "Nezavisna odredišta"),
    "th.dns": ("DNS", "DNS"),
    "th.wan": ("WAN / optical", "WAN / optika"),
    "th.other_path": ("Other connection", "Druga veza"),
    "th.first_fail": ("First failed check", "Prva neuspjela provjera"),
    "th.recovered": ("First successful check", "Prva uspješna provjera"),
    "th.last_ok": ("Last success before", "Posljednji uspjeh prije"),
    "th.port": ("Port", "Port"),
    "th.link": ("Link", "Veza"),
    "th.errors": ("Error delta", "Nove greške"),
    "th.signal": ("Signal dBm min / avg / max", "Signal dBm min / prosj. / maks."),
    "th.channel": ("Channels", "Kanali"),
    "th.roams": ("Access point changes", "Promjene pristupne tačke"),
    "th.samples": ("Samples", "Uzorci"),
    "th.device": ("Device checks", "Provjere uređaja"),
    # metrics
    "m.availability": ("Internet availability", "Dostupnost interneta"),
    "m.coverage": ("Measurement coverage", "Pokrivenost mjerenjem"),
    "m.downtime": ("Confirmed downtime", "Potvrđeni prekid"),
    "m.unknown": ("Not measured", "Nije izmjereno"),
    "m.gateway_ms": ("Gateway latency avg", "Prosječno kašnjenje do prolaza"),
    "m.gateway_loss": ("Gateway packet loss", "Gubitak paketa do prolaza"),
    "m.tcp_ms": ("Internet TCP latency avg", "Prosječno TCP kašnjenje do interneta"),
    "m.tcp_fail": ("Internet TCP failed checks", "Neuspjele TCP provjere interneta"),
    "m.dns_ms": ("DNS latency avg", "Prosječno DNS kašnjenje"),
    "m.dns_fail": ("DNS failed checks", "Neuspjele DNS provjere"),
    "m.https_ms": ("HTTPS latency avg", "Prosječno HTTPS kašnjenje"),
    "m.https_fail": ("HTTPS failed checks", "Neuspjele HTTPS provjere"),
    "m.incidents": ("Incidents", "Incidenti"),
    "m.both": ("Both connections down at once (minute resolution)",
               "Obje veze istovremeno u prekidu (rezolucija minute)"),
    "m.service": ("Site Internet service (either connection)",
                  "Internetska usluga lokacije (bilo koja veza)"),
    "m.service_down": ("Site without Internet on every connection",
                       "Lokacija bez interneta na svim vezama"),
    "m.trading_down": ("Downtime in trading hours", "Prekid u radnom vremenu"),
    # check kinds
    "k.gateway": ("Gateway (ICMP)", "Mrežni prolaz (ICMP)"),
    "k.tcp": ("Internet (direct TCP)", "Internet (direktni TCP)"),
    "k.dns": ("DNS resolvers", "DNS serveri"),
    "k.system_dns": ("Windows DNS", "Windows DNS"),
    "k.https": ("HTTPS", "HTTPS"),
    "k.device": ("Local devices", "Lokalni uređaji"),
    "k.link": ("Adapter link", "Veza adaptera"),
    "k.wifi": ("Wi-Fi radio", "Wi-Fi radio"),
    "k.internet": ("Internet (quorum)", "Internet (kvorum)"),
    "k.counters": ("Adapter counters", "Brojači adaptera"),
    "k.health": ("Monitor health", "Stanje nadzora"),
    "k.event": ("Windows events", "Windows događaji"),
    "k.gap": ("Monitoring gaps", "Praznine u nadzoru"),
    "k.switch": ("Switch", "Preklopnik"),
    "k.router": ("Router", "Ruter"),
    # states
    "st.up": ("up", "radi"),
    "st.down": ("down", "prekid"),
    "st.mixed": ("intermittent", "povremeno"),
    "st.nodata": ("no data", "nema podataka"),
    "legend.up": ("Working", "Radi"),
    "legend.down": ("Confirmed interruption in interval", "Potvrđen prekid u intervalu"),
    "legend.partial": ("Partly measured", "Djelimično izmjereno"),
    "legend.nodata": ("Not measured", "Nije izmjereno"),
    # sentences
    "s.headline_ok": ("No confirmed Internet interruption on either connection in this period.",
                      "U ovom periodu nije potvrđen prekid interneta ni na jednoj vezi."),
    "s.headline_down": ("Confirmed Internet interruptions: {eth} on Ethernet, {wifi} on Wi-Fi.",
                        "Potvrđeni prekidi interneta: {eth} na Ethernet vezi, {wifi} na Wi-Fi vezi."),
    "s.headline_nodata": ("There are no Internet measurements for this period.",
                          "Za ovaj period nema mjerenja interneta."),
    "s.coverage_low": ("Only {cov} of the period was measured; the rest is unknown, not up or down.",
                       "Izmjereno je samo {cov} perioda; ostatak je nepoznat, a ne ispravan ili u prekidu."),
    "s.impact_trading": ("{dur} of confirmed downtime fell within trading hours ({open}:00–{close}:00).",
                         "{dur} potvrđenog prekida bilo je u radnom vremenu ({open}:00–{close}:00)."),
    "s.impact_none": ("No confirmed downtime fell within trading hours ({open}:00–{close}:00).",
                      "U radnom vremenu ({open}:00–{close}:00) nije potvrđen prekid."),
    "s.impact_both": ("Both connections were down at the same time for {dur} (minute resolution); "
                      "switching connection would not have helped then.",
                      "Obje veze bile su istovremeno u prekidu {dur} (rezolucija minute); "
                      "prelazak na drugu vezu tada ne bi pomogao."),
    "s.impact_both_svc": ("Every monitored connection was down at the same time for {dur}; "
                          "switching connection would not have helped then.",
                          "Sve nadzirane veze bile su istovremeno u prekidu {dur}; prelazak na drugu "
                          "vezu tada ne bi pomogao."),
    "s.impact_devices": ("During interruptions, {role} checks failed {failed} of {total} times.",
                         "Tokom prekida provjere uređaja {role} nisu uspjele {failed} od {total} puta."),
    "s.impact_staff": ("Problem reports recorded by staff in this period: {n}.",
                       "Prijave problema koje je osoblje evidentiralo u ovom periodu: {n}."),
    "a.coverage": ("Keep the monitoring PC on and recording: {dur} of this period is not measured.",
                   "Neka nadzorni računar bude uključen i snima: {dur} ovog perioda nije izmjereno."),
    "a.isp": ("Send the ISP investigation report: independent Internet destinations failed while the "
              "local gateway answered (intervals: {n}).",
              "Pošaljite provajderu zahtjev za provjeru: nezavisna internetska odredišta nisu odgovarala "
              "dok je lokalni mrežni prolaz odgovarao (broj intervala: {n})."),
    "a.local": ("Check local equipment first: the local gateway also stopped answering during "
                "some interruptions (count: {n}).",
                "Prvo provjerite lokalnu opremu: lokalni mrežni prolaz također nije odgovarao tokom "
                "nekih prekida (broj: {n})."),
    "a.wifi": ("Prefer Ethernet for POS and printers: Wi-Fi had {wifi} of confirmed downtime against "
               "{eth} on Ethernet.",
               "Za kase i štampače koristite Ethernet: Wi-Fi je imao {wifi} potvrđenog prekida, "
               "a Ethernet {eth}."),
    "a.none": ("No action needed based on the measurements in this period.",
               "Na osnovu mjerenja u ovom periodu nije potrebna radnja."),
    "a.incident": ("Incident follow-up: {text}", "Praćenje incidenta: {text}"),
    "s.method": ("Each connection is measured separately and bound to its own adapter. An Internet "
                 "interruption is confirmed only when at least two independent Internet destinations "
                 "that previously answered on that connection fail with no success; one successful "
                 "destination counts as working. Periods without measurements are reported as unknown.",
                 "Svaka veza mjeri se posebno i vezana je za svoj adapter. Prekid interneta potvrđuje se "
                 "samo kada najmanje dva nezavisna internetska odredišta, koja su ranije odgovarala na "
                 "toj vezi, ne odgovore, bez ijednog uspjeha; jedno uspješno odredište znači da veza radi. "
                 "Periodi bez mjerenja prikazuju se kao nepoznati."),
    "s.isp_intro": ("We monitor our Internet service at {site} continuously from a dedicated PC. "
                    "At the times below, independent Internet destinations did not answer on our "
                    "connection while our local gateway (router) continued to answer. We ask you to "
                    "check your network, line and equipment logs for these times.",
                    "Našu internetsku uslugu na lokaciji {site} stalno nadziremo s posebnog računara. "
                    "U navedenim terminima nezavisna internetska odredišta nisu odgovarala na našoj vezi, "
                    "dok je naš lokalni mrežni prolaz (ruter) i dalje odgovarao. Molimo vas da za ova "
                    "vremena provjerite svoju mrežu, liniju i zapise opreme."),
    "s.isp_scope": ("This report states measurements only. It does not claim where the fault lies; "
                    "it asks for your investigation.",
                    "Ovaj izvještaj navodi samo mjerenja. Ne tvrdi gdje je kvar; traži vašu provjeru."),
    "s.isp_none": ("No interval in this period meets the criteria (independent destinations failing "
                   "while the local gateway answered). There is nothing to send.",
                   "Nijedan interval u ovom periodu ne ispunjava uslove (nezavisna odredišta ne odgovaraju "
                   "dok lokalni mrežni prolaz odgovara). Nema šta da se pošalje."),
    "s.isp_excluded": ("Interruptions left out of this request: {n}. During these the local gateway also "
                       "failed or was not measured, so local equipment should be checked first.",
                       "Prekidi izostavljeni iz ovog zahtjeva: {n}. Tokom njih ni lokalni mrežni prolaz nije "
                       "odgovarao ili nije bio mjeren, pa prvo treba provjeriti lokalnu opremu."),
    "s.isp_request": ("Please confirm whether your monitoring shows faults, maintenance, line "
                      "errors or loss of optical signal at these times, and tell us the reference "
                      "number of the investigation.",
                      "Molimo potvrdite da li vaš nadzor u ovim terminima pokazuje kvarove, radove, "
                      "greške na liniji ili gubitak optičkog signala, i javite nam broj predmeta."),
    "s.gw_answered": ("gateway answered {ok} of {n}", "prolaz odgovorio {ok} od {n}"),
    "s.gw_failed": ("gateway failed {failed} of {n}", "prolaz nije odgovorio {failed} od {n}"),
    "s.direct": ("{failed} of {total} failed", "{failed} od {total} bez odgovora"),
    "s.los": ("loss of optical signal reported", "prijavljen gubitak optičkog signala"),
    "s.precise": ("exact", "tačno"),
    "s.minute": ("per minute", "po minuti"),
    "s.timing_note": ("Timing: \"exact\" comes from individual checks (first failed and first "
                      "successful check); \"per minute\" comes from one-minute summaries.",
                      "Vremena: \"tačno\" potiče iz pojedinačnih provjera (prva neuspjela i prva "
                      "uspješna provjera); \"po minuti\" potiče iz jednominutnih sažetaka."),
    "sec.latency": ("Latency, hourly average", "Kašnjenje, prosjek po satu"),
    "m.errors": ("New adapter errors and discards", "Nove greške i odbačeni paketi adaptera"),
    "m.errors_period": ("New adapter receive/send errors (whole period)",
                        "Nove greške prijema/slanja adaptera (cijeli period)"),
    "m.outside": ("Measured outside the expected site (excluded)",
                  "Mjereno izvan očekivane lokacije (isključeno)"),
    "s.whole_period": ("whole period", "cijeli period"),
    "s.last_hour": ("last hour {start}–{end}", "posljednji sat {start}–{end}"),
    "s.not_reconstructed": ("not reconstructed (reading limit)", "nije rekonstruisano (ograničenje čitanja)"),
    "s.outside_short": ("outside expected site", "izvan očekivane lokacije"),
    "th.quality": ("Signal quality", "Kvalitet signala"),
    "m.link": ("Link speed", "Brzina veze"),
    "tz": ("Time zone", "Vremenska zona"),
    "st.down_span": ("down {a}–{b}", "prekid {a}–{b}"),
    "th.timing": ("Timing", "Vremena"),
    "s.staff_intro": ("Each staff report is compared with what was measured within five minutes "
                      "before and after it. Staff times are approximate; gaps mean nothing was measured.",
                      "Svaka prijava osoblja upoređena je s mjerenjima pet minuta prije i poslije. "
                      "Vremena prijava su približna; praznina znači da ništa nije izmjereno."),
    "s.staff_none": ("No staff reports in this period.", "U ovom periodu nema prijava osoblja."),
    "s.gap_in_window": ("not measured for {dur}", "nije mjereno {dur}"),
    "s.no_incidents": ("No incidents in this period.", "U ovom periodu nema incidenata."),
    "s.no_events": ("No Windows network events recorded.", "Nema zabilježenih Windows mrežnih događaja."),
    "s.no_equipment": ("No switch or router observations recorded.",
                       "Nema zabilježenih zapažanja o preklopniku ili ruteru."),
    "s.no_interventions": ("No interventions recorded in this period.",
                           "U ovom periodu nema zabilježenih intervencija."),
    "s.intervention_window": ("Compared {dur} before with {dur} after the change.",
                              "Upoređeno je {dur} prije i {dur} poslije promjene."),
    "s.incident_missing": ("Incident not found.", "Incident nije pronađen."),
    "s.no_gaps": ("Measurements cover the whole period.", "Mjerenja pokrivaju cijeli period."),
    "s.gaps_total": ("Periods without measurements: {n}, {dur} in total.",
                     "Periodi bez mjerenja: {n}, ukupno {dur}."),
    "s.health": ("Monitor health checks: healthy {ok}, with problems {bad}.",
                 "Provjere stanja nadzora: ispravne {ok}, s problemom {bad}."),
    # limitations
    "l.rollup": ("Figures for the whole period come from one-minute summaries; individual checks "
                 "are used only for interruption times, staff windows and evidence.",
                 "Brojke za cijeli period potiču iz jednominutnih sažetaka; pojedinačne provjere "
                 "koriste se samo za vremena prekida, prozore prijava i dokaze."),
    "l.percentiles": ("Percentiles (p50/p95) are computed only for periods up to 6 hours.",
                      "Percentili (p50/p95) računaju se samo za periode do 6 sati."),
    "l.detail_window": ("Wi-Fi signal, link speed and adapter counter details come only from the last "
                        "hour of the period ({start} – {end}); individual checks are not re-read for "
                        "the whole period.",
                        "Podaci o Wi-Fi signalu, brzini veze i brojačima adaptera potiču samo iz "
                        "posljednjeg sata perioda ({start} – {end}); pojedinačne provjere ne čitaju se "
                        "ponovo za cijeli period."),
    "l.events_records": ("For periods longer than 6 hours, Windows events come from the stored event "
                         "records only.",
                         "Za periode duže od 6 sati Windows događaji potiču samo iz sačuvanih zapisa "
                         "događaja."),
    "l.staff_budget": ("Staff reports shown without the ±5 minute reconstruction because of the "
                       "reading limit: {n}.",
                       "Prijave osoblja prikazane bez rekonstrukcije ±5 minuta zbog ograničenja "
                       "čitanja: {n}."),
    "l.outside": ("Checks made outside the expected site network ({dur}) are excluded from restaurant "
                  "figures and from ISP evidence; that time counts as not measured.",
                  "Provjere izvršene izvan očekivane mreže lokacije ({dur}) isključene su iz brojki "
                  "za restoran i iz dokaza za provajdera; to vrijeme se računa kao neizmjereno."),
    "l.site_unrecorded": ("Some summaries do not record whether checks ran on the expected site "
                          "network, so off-site periods cannot be excluded for them; the site is "
                          "not verified for those measurements.",
                          "Dio sažetaka ne bilježi da li su provjere rađene na očekivanoj mreži "
                          "lokacije, pa se periodi izvan lokacije za njih ne mogu isključiti; lokacija "
                          "za ta mjerenja nije provjerena."),
    "l.site_unconfirmed": ("Listed intervals without positive confirmation of the site network: {n}.",
                           "Navedeni intervali bez potvrde mreže lokacije: {n}."),
    "l.minute_only": ("Interruptions listed at minute resolution: {n}. Individual checks were "
                      "unavailable or the interval was too long to rescan.",
                      "Prekidi navedeni s rezolucijom minute: {n}. Pojedinačne provjere nisu bile "
                      "dostupne ili je interval bio predug za ponovni pregled."),
    "l.capped": ("Some detailed data was truncated at a fixed limit to keep the report fast: {what}.",
                 "Dio detaljnih podataka skraćen je na fiksnoj granici radi brzine: {what}."),
    "l.no_internet": ("No Internet quorum summaries exist; availability cannot be stated.",
                      "Nema sažetaka internetskog kvoruma; dostupnost se ne može navesti."),
    "l.no_wan": ("No router WAN or optical signal data was available.",
                 "Nisu bili dostupni podaci o WAN vezi ili optičkom signalu rutera."),
    "l.text": ("Incident titles and evidence are shown as recorded by the analysis engine.",
               "Nazivi incidenata i dokazi prikazani su onako kako ih je zabilježila analiza."),
    "l.fallback": ("Minute summaries were rebuilt from individual checks for this report.",
                   "Jednominutni sažeci ponovo su izračunati iz pojedinačnih provjera."),
    "l.no_rollups": ("No measurements were found in this period.",
                     "U ovom periodu nisu pronađena mjerenja."),
}

LANGS = ("en", "bs")


class Text:
    def __init__(self, language: str = "en"):
        if language not in LANGS:
            raise ValueError("language must be 'en' or 'bs'")
        self.lang = language
        self.i = LANGS.index(language)

    def __call__(self, key: str, **kw) -> str:
        s = STRINGS[key][self.i]
        return s.format(**kw) if kw else s

    def has(self, key: str) -> bool:
        return key in STRINGS

    # --- numbers -------------------------------------------------------------------------
    def num(self, v: float | None, digits: int = 1) -> str:
        if v is None:
            return "—"
        s = f"{v:,.{digits}f}"
        if self.lang == "bs":
            s = s.replace(",", "_").replace(".", ",").replace("_", ".")
        return s

    def pct(self, v: float | None, digits: int | None = None) -> str:
        if v is None:
            return "—"
        if digits is None:
            digits = 3 if 99.0 <= v < 100.0 else 1
            if v >= 100.0:
                digits = 0
        s = self.num(v, digits)
        return f"{s} %" if self.lang == "bs" else f"{s}%"

    def ms(self, v: float | None) -> str:
        if v is None:
            return "—"
        return f"{self.num(v, 0 if v >= 100 else 1)} ms"

    def dur(self, ms: float | None) -> str:
        if ms is None:
            return "—"
        ms = max(0, int(ms))
        if ms == 0:
            return "0 s" if self.lang == "bs" else "0 s"
        s = ms // 1000
        if s < 60:
            return f"{s} s"
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        d, h = divmod(h, 24)
        dlabel = "d" if self.lang == "en" else "d"
        if d:
            return f"{d} {dlabel} {h} h {m:02d} min"
        if h:
            return f"{h} h {m:02d} min"
        return f"{m} min {s:02d} s"

    # --- time ----------------------------------------------------------------------------
    def local(self, ms: int) -> dt.datetime:
        return dt.datetime.fromtimestamp(ms / 1000, ZONE)

    def dt(self, ms: int | None, seconds: bool = True, offset: bool = True) -> str:
        if ms is None:
            return "—"
        t = self.local(ms)
        date = t.strftime("%Y-%m-%d") if self.lang == "en" else t.strftime("%d.%m.%Y.")
        clock = t.strftime("%H:%M:%S" if seconds else "%H:%M")
        off = ""
        if offset:
            o = t.strftime("%z")
            off = f" UTC{o[:3]}:{o[3:]}"
        return f"{date} {clock}{off}"

    def utc(self, ms: int | None) -> str:
        if ms is None:
            return "—"
        return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")

    def date(self, ms: int) -> str:
        t = self.local(ms)
        return t.strftime("%Y-%m-%d") if self.lang == "en" else t.strftime("%d.%m.%Y.")

    def weekday(self, ms: int) -> str:
        names = (("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"),
                 ("pon", "uto", "sri", "čet", "pet", "sub", "ned"))[self.i]
        return names[self.local(ms).weekday()]

    def clock(self, ms: int, seconds: bool = False) -> str:
        return self.local(ms).strftime("%H:%M:%S" if seconds else "%H:%M")

    def span(self, start_ms: int, end_ms: int) -> str:
        return f"{self.dt(start_ms, False)} – {self.dt(end_ms, False)}"

    def path(self, p: str) -> str:
        return self(p) if p in ("Ethernet", "Wi-Fi") else p

    def short(self, p: str) -> str:
        """Compact connection label for dense tables (names are the same in both languages)."""
        return p

    def kind(self, k: str) -> str:
        key = f"k.{k}"
        return self(key) if key in STRINGS else k
