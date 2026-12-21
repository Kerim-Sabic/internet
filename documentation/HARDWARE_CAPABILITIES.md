# Hardware capabilities: TL-SG105E V5.40 switch and Huawei HG8247U router

VERA NOC gets switch and router evidence **only** from readings that a person collects. No supported automated readout has been verified for this switch revision. Neither device is polled, signed into or discovered automatically, and no credentials are stored. This file sets out what the vendor documents verify, what VERA relies on, and where its limits are.

## Primary sources (read 2026-12-21)

| Key | Document | URL | Date |
|---|---|---|---|
| S1 | TP-Link support download page, TL-SG105E hardware **V5.40** (UAE site) | https://www.tp-link.com/ae/support/download/tl-sg105e/v5.40/ | accessed 2026-12-21 |
| S2 | *TL-SG105E(UN) V5.40 & TL-SG108E(UN) V6.40 & TL-SG116E(UN) V2.40 Datasheet* (linked from S1 as "TL-SG105E(UN)_V5.4_Datasheet") | https://www.tp-link.com/ae/document/123906/ → static.tp-link.com/upload/product-overview/2026/202606/20260612/… | file Last-Modified 2026-06-12 |
| S3 | *Easy Smart Configuration Utility User Guide* (1910013735, 86 pages; linked from S1) | https://www.tp-link.com/ae/document/13823/ → static.tp-link.com/upload/manual/2025/202510/20251023/… | file Last-Modified 2025-10-23 |

When it was read, S1 listed the datasheet, installation guides, the Utility user guide and Easy Smart Configuration Utility v1.3.20.0 (published 2025-04-08). It listed no firmware for V5.40 on that regional page. S3 says that its screenshots use a TL-SG1016PE as the example and that features "may vary by model and software version".

No official HG8247U read-only telemetry interface or model-specific optical limits were verified. The Huawei section describes what VERA can import from operator readings.

## TL-SG105E V5.40: verified facts

| Fact | Value | Source |
|---|---|---|
| Interfaces | 5 × 10/100/1000 Mbps RJ45, auto MDI/MDI-X, auto-negotiation | S2 |
| Switching capacity / forwarding | 10 Gbps / 7.44 Mpps | S2 |
| MAC table / buffer / jumbo | 2K / 1 Mbit / 16 KB | S2 |
| Power | External adapter 5 V / 0.6 A, max 2.82 W, fanless | S2 |
| Management | Web-based GUI and Easy Smart Configuration Utility (the methods the datasheet lists) | S2 |
| Front panel | Ports 1→5 left to right, port 5 in its own frame, Power LED on the right; two LEDs per jack labelled "1000M" and "10M/100M" | S2 product picture |
| Port Statistics | Port, Status (Enable/Disable), Link Status (e.g. "Link Down", "1000M Full"), TxGoodPkt, TxBadPkt, RxGoodPkt, RxBadPkt, plus Clear and Refresh buttons | S3 p.42 |
| BadPkt | Frames > 1518 B, < 64 B, or with a bad FCS. With jumbo frames, 1519–10000 B frames count as Good **and** Bad and are forwarded | S3 p.43 |
| Port Setting | Speed/Duplex "Actual" column (e.g. "LinkDown", "1000MF") | S3 p.32 |
| Cable Test | Test per port or Test All. Results are Normal, Close (or Short), Open and Crosstalk, plus Cable Fault Distance (m): cable length when Normal, distance to the fault otherwise | S3 p.46–47 |
| System Info | Description, MAC, IP, mask, gateway, firmware and hardware version. The documented page shows no uptime field | S3 p.15 |

## What VERA relies on

| Capability | Status | Basis |
|---|---|---|
| Port counters, admin status, link state | operator-read | Port Statistics (S3 p.42) |
| Actual speed/duplex | operator-read | Port Setting (S3 p.32) |
| Cable diagnostics | maintenance only | S3 does not say whether the test interrupts the link, so VERA treats it as disruptive. VERA never runs it; its "Cable test guide" only explains the steps and records the operator's result |
| Byte counters / bandwidth | not documented | S3 p.42 lists packet counters only. VERA derives no bandwidth from packets |
| Separate CRC/FCS counter | not documented | BadPkt combines oversize, undersize and bad-FCS frames (S3 p.43), so VERA does not label it CRC |
| Uptime / reboot time | not documented | The System Info page in S3 p.15 shows no uptime. A reboot is known only if the operator records it |
| Automated readout (SNMP, syslog, API, CLI) | not verified | None is listed in S2 or S3. No supported automated readout has been verified for this revision, so VERA uses none |
| Counter width / rollover | undocumented | A decrease is reported as a discontinuity. No rollover is assumed |
| LED state | not observed | LEDs are drawn unlit |
| Network discovery | not used | The vendor Utility searches the network (S3 p.9). VERA does not |

## How counters are interpreted

- **Deltas are exact or absent.** A delta is shown only when both readings are known and no Clear or reboot was recorded between them.
- **Discontinuities** are classified as follows:
  - `operator_clear` or `operator_reboot`: the operator recorded the event. Values after it count only since the reset.
  - `all_decreased`: every non-zero counter fell. This is consistent with Clear or a reboot, which cannot be told apart.
  - `partial_decrease`: some counters fell. This could be a rollover, a reset or an entry error; nothing is corrected.
- **Bad share** is shown as the exact fraction `bad / (good + bad)` for an interval and for the counter total. It is not a CRC rate.
- **Timing.** A link change or BadPkt increase is placed in the *window* between two readings, never at a guessed instant.

## Huawei HG8247U: what VERA accepts

Accepted input is text pasted from the router's status pages, a typed template, a local screenshot read by OCR (after confirmation), or an exported log file. The parser recognises common label wordings, and the operator reviews a preview before anything is saved.

- **Optical:** Rx/Tx dBm, LOS, PON registration state (O1–O7 when printed), module temperature, voltage and bias. A reference range is kept only when the router printed it, and is shown as "router's reference". **No thresholds are applied.**
- **WAN:** state, session duration (giving a *derived* session start), and the address *class* only (private / CGNAT / public).
- **Local:** LAN1/LAN2 link, speed and duplex. LAN2 is shown as "→ switch port 01 (planned)".
- **Management:** uptime (giving a *derived* boot time), CPU %, memory % (values outside 0–100 are rejected), and alarms.
- **Logs:** timestamped lines, redacted and categorised. Their times come from the router clock and are marked unverified.
- **Never stored:** serial numbers, MACs, LOID, account and user names, passwords and keys, DNS and gateway addresses, IP and IPv6 addresses (reduced to a class), e-mail addresses, and long hex identifiers.

## Planned site cabling (not yet verified on site)

| Port | Role | Peer | Cable |
|---|---|---|---|
| 01 | Uplink | Huawei HG8247U LAN2 | 25 m CAT6 S/FTP |
| 02 | POS | POS terminal | 0.5 m patch |
| 03 | Monitoring | Surface dock (this PC) | 0.5 m patch |
| 04 | Spare | — | — |
| 05 | Spare | — | — |

`settings['switch_plan']` may override entries, e.g. `[{"port": 4, "role": "Printer", "status": "verified"}]`.

## Optional screenshot OCR

`app/equipment/ocr.py` uses the Windows built-in `Windows.Media.Ocr` through Windows PowerShell 5.1. It needs no download and no network, and it runs only after the operator confirms. The image is read in place and never stored. Rows are rebuilt from word boxes. Windows OCR often drops single-digit cells, so every value must be checked in the editable review grid. If an OCR language or PowerShell is missing, the feature reports itself unavailable.

## Records (kinds `switch`, `router`)

The schemas are pinned on the team board ("Equipment records (switch/router) schema"). Each record's `ts_ms` is the operator's observation time, in UTC ms. Records are small: a five-port snapshot is under 4 KB, and logs are capped at 300 events of 160 characters.
