# Onedir keeps a single set of DLLs for the UI, recorder, supervisor and scheduled exports.
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

root = Path(SPECPATH).parent
assets = root / "build" / "assets"
datas = collect_data_files("tzdata") + collect_data_files(
    "reportlab", includes=["fonts/Vera*.ttf", "fonts/bitstream-vera-license.txt"])
datas += [(str(assets / "notices"), "notices")]
analysis = Analysis(
    [str(root / "vera.py")],
    pathex=[str(root)],
    binaries=[], datas=datas,
    hiddenimports=["win32crypt", "pywintypes", "encodings.idna"],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=[
        "tkinter", "IPython", "jupyter", "matplotlib", "pandas", "numpy", "scipy",
        "pytest", "PyQt5", "PyQt6", "PySide2", "unittest.mock", "pydoc_data",
        "setuptools", "pkg_resources", "pip",
        "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtWebEngineCore",
    ],
    noarchive=False,
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive, analysis.scripts, [], name="VeraNOC", exclude_binaries=True,
    console=False, debug=False, strip=False, upx=False, disable_windowed_traceback=False,
    version=str(root / "packaging" / "version.txt"), icon=str(assets / "VeraNOC.ico"),
    uac_admin=False, uac_uiaccess=False,
)
dist = COLLECT(exe, analysis.binaries, analysis.datas, strip=False, upx=False, name="VeraNOC")
