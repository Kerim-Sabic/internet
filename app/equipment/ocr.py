"""Optional, entirely offline screenshot OCR using Windows' built-in OCR engine.

* Uses Windows.Media.Ocr through Windows PowerShell 5.1, which ships with
  Windows.  Nothing is downloaded or installed; no network is used.
* Only runs after the operator confirms in the UI (see ui.equipment_pages).
* The image is read in place and never copied or stored; only the recognised
  text is returned, and the operator reviews it before anything is saved.
* If PowerShell, the WinRT OCR types or an OCR language are missing, the
  feature reports itself unavailable.
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

TAB, NEWLINE = chr(9), chr(10)
TIMEOUT_S = 40.0
MAX_IMAGE_BYTES = 25_000_000
EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".tif", ".tiff")

_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op, [Type]$type) {
  $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
  $null = $task.Wait(-1)
  $task.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) { Write-Output 'VERA-OCR-NO-LANGUAGE'; exit 3 }
if ($env:VERA_OCR_CHECK -eq '1') { Write-Output 'VERA-OCR-OK'; exit 0 }
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync($env:VERA_OCR_PATH)) ([Windows.Storage.StorageFile])
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
  $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bitmap = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  $result = Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
  [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
  foreach ($line in $result.Lines) { foreach ($w in $line.Words) {
    $r = $w.BoundingRect
    Write-Output ('W' + [char]9 + [int]$r.X + [char]9 + [int]$r.Y + [char]9 + [int]$r.Width + [char]9 + [int]$r.Height + [char]9 + $w.Text)
  } }
} finally { $stream.Dispose() }
"""

Runner = Callable[[list[str], dict, float], tuple[int, str]]


def _default_runner(args: list[str], env: dict, timeout: float) -> tuple[int, str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(args, env=env, capture_output=True, timeout=timeout, creationflags=flags)
    out = proc.stdout.decode("utf-8", "replace")
    return proc.returncode, out


def _powershell() -> str | None:
    if sys.platform != "win32":
        return None
    root = os.environ.get("SystemRoot", r"C:\Windows")
    candidate = Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(candidate) if candidate.exists() else shutil.which("powershell.exe")


def _args(exe: str) -> list[str]:
    encoded = base64.b64encode(_SCRIPT.encode("utf-16-le")).decode("ascii")
    return [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", encoded]


def available(runner: Runner | None = None) -> tuple[bool, str]:
    """(usable, explanation).  Runs a local check that creates the OCR engine only."""
    exe = _powershell()
    if not exe:
        return False, "Windows PowerShell was not found; screenshot OCR is unavailable on this computer."
    env = {**os.environ, "VERA_OCR_CHECK": "1"}
    try:
        code, out = (runner or _default_runner)(_args(exe), env, TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Windows OCR could not start ({type(exc).__name__})."
    if "VERA-OCR-OK" in out:
        return True, "Windows built-in OCR is available (offline)."
    if "VERA-OCR-NO-LANGUAGE" in out:
        return False, "Windows OCR has no recognition language installed; type or paste the values instead."
    return False, "Windows OCR is not available on this computer; type or paste the values instead."


def recognise(path: str | os.PathLike, runner: Runner | None = None) -> str:
    """Recognised text of a local image.  Raises ValueError with a readable reason."""
    p = Path(path)
    if p.suffix.lower() not in EXTENSIONS:
        raise ValueError("Choose a PNG, JPEG, BMP, GIF or TIFF screenshot.")
    if not p.is_file():
        raise ValueError("The screenshot file was not found.")
    if p.stat().st_size > MAX_IMAGE_BYTES:
        raise ValueError("The screenshot is larger than 25 MB.")
    exe = _powershell()
    if not exe and runner is None:
        raise ValueError("Windows PowerShell was not found; OCR is unavailable.")
    env = {**os.environ, "VERA_OCR_PATH": str(p.resolve()), "VERA_OCR_CHECK": "0"}
    try:
        code, out = (runner or _default_runner)(_args(exe or "powershell.exe"), env, TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise ValueError("OCR took too long and was stopped.") from None
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"OCR could not run ({type(exc).__name__}).") from None
    if "VERA-OCR-NO-LANGUAGE" in out:
        raise ValueError("Windows OCR has no recognition language installed.")
    if code != 0:
        raise ValueError("Windows OCR failed on this image.")
    return rows_from_words(out)


def rows_from_words(out: str) -> str:
    """Rebuild table rows from OCR word boxes.

    Windows OCR reads a table column by column; grouping words by vertical
    centre restores the rows, and wide horizontal gaps become tabs.
    """
    words = []
    for line in out.splitlines():
        parts = line.split(TAB, 5)
        if len(parts) == 6 and parts[0] == "W":
            try:
                x, y, w, h = (int(v) for v in parts[1:5])
            except ValueError:
                continue
            words.append((x, y, w, max(h, 1), parts[5]))
    if not words:
        return out.strip()
    heights = sorted(w[3] for w in words)
    tol = max(3, heights[len(heights) // 2] * 0.6)
    rows: list[list[tuple]] = []
    for word in sorted(words, key=lambda w: w[1] + w[3] / 2):
        centre = word[1] + word[3] / 2
        if rows and abs(rows[-1][0][1] + rows[-1][0][3] / 2 - centre) <= tol:
            rows[-1].append(word)
        else:
            rows.append([word])
    text_rows = []
    for row in rows:
        row.sort(key=lambda w: w[0])
        median_h = sorted(w[3] for w in row)[len(row) // 2]
        pieces = [row[0][4]]
        for prev, cur in zip(row, row[1:]):
            gap = cur[0] - (prev[0] + prev[2])
            pieces.append((TAB if gap > median_h * 1.2 else " ") + cur[4])
        text_rows.append("".join(pieces))
    return NEWLINE.join(text_rows)
