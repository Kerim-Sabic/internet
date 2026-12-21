# VERA NOC

Windows 11 desktop network monitor for Vera Italia, Sarajevo.

## Run on another Windows PC

1. [Download the portable Windows x64 ZIP](https://github.com/Kerim-Sabic/internet/raw/refs/heads/main/windows/VeraNOC-1.0-windows-x64.zip).
2. Right-click the ZIP and choose **Extract All**. Open the extracted **VeraNOC** folder.
3. Double-click **VeraNOC.exe**. Keep the **_internal** folder beside the executable. Python installation is unnecessary. This build is unsigned.
4. Connect Ethernet and Wi-Fi. Recording starts automatically. In **Settings**, confirm the restaurant gateway and Wi-Fi name. Use **Remember this gateway** on site where the gateway is available in the Windows cache.
5. Enable public checks only after approving the destinations. Open **Interface verification** to see whether Windows can prove two independent paths. Confirm POS and printer identities in **Devices**.

The first run uses local adapter information and private gateway checks. Public internet tests and outbound notifications are off by default. A local gateway reply alone cannot establish internet availability. The restaurant installation still needs live validation.

**Report a problem** records a timestamp for later investigation. Closing the window minimizes it to the tray. Use **Exit completely** to stop the recorder and dashboard.

Recordings, credentials, reports and logs stay in the current Windows account under `%LOCALAPPDATA%\VeraNOC`. This repository contains no recordings from the computer used to build the app. Switch and Huawei readings require operator-assisted import. No automated management interface has been verified for either device.

## Pokretanje na drugom računaru

Preuzmite ZIP, raspakujte cijelu arhivu i pokrenite **VeraNOC.exe**. Ostavite mapu **_internal** uz program. U postavkama potvrdite mrežu restorana. Javne provjere i slanje obavijesti su isključeni dok ih ne odobrite. Opcija **Report a problem** bilježi vrijeme problema.

## Build from source

Use 64-bit Python 3.12 and PowerShell on Windows.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\build.ps1 -Python .\.venv\Scripts\python.exe
```

The build runs the offline suite and verifies the packaged executable in a temporary profile. The output is in `dist`. To run from source, use `.\.venv\Scripts\python.exe vera.py`. Use `--self-test` for the offline checks.

See [hardware capabilities](documentation/HARDWARE_CAPABILITIES.md), [Windows interfaces](documentation/NATIVE.md), [probes](documentation/PROBES.md), [incident analysis](documentation/ANALYSIS.md), [statistics](documentation/STATISTICS.md), [reports](documentation/REPORTS.md) and [legacy import](documentation/LEGACY.md).
