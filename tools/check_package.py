"""Gate a Windows build using an isolated, network-free profile."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile


def verify(bundle: Path):
    exe = (bundle / "VeraNOC.exe").resolve(strict=True)
    forbidden = (".db", ".sqlite", ".sqlite3", ".log", ".bak", ".csv", ".env", ".zip")
    for path in bundle.rglob("*"):
        if path.relative_to(bundle).as_posix() == "_internal/base_library.zip":
            continue  # The frozen Python standard library supplied by PyInstaller.
        if path.is_file() and (path.suffix.lower() in forbidden or path.name.lower() in
                               ("settings.json", "report.html", "events.txt", "incidents.txt")
                               or path.name.startswith("alert-")):
            raise ValueError(f"Unexpected personal or runtime file in package: {path}")
    with tempfile.TemporaryDirectory(prefix="vera-verify-") as folder:
        cmd = [str(exe), "--data-dir", folder, "--self-test"]
        run = subprocess.run(cmd, timeout=90, cwd=folder, check=False)
        checks = json.loads((Path(folder)/"self-test.json").read_text(encoding="utf-8"))
        for c in checks:
            print("OK" if c["ok"] else "FAIL", c["name"], c.get("error", ""))
        if not checks or run.returncode or not all(c["ok"] for c in checks):
            raise SystemExit("The built application failed its local self-test.")
    print(f"{len(checks)} checks passed in the packaged application.")


if __name__ == "__main__":
    verify(Path(sys.argv[1]))
